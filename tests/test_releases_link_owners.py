# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A link Noust makes for an application belongs to the account that owns what it leads into.

The web server follows a link under an application's directory only to what the link's owner owns
(``tests/test_webserver_links.py``). ``current``, ``workers``, the colors and the links into
``shared/`` were root's, and a site that checks from the application's directory would refuse them:
each now takes the owner of the release it points at, or of ``shared/``, set on the link before it
takes its place, so no request sees it with another. Never the owner of the entry it names: a path
under ``shared/`` is the application's to replace. A call that makes a link and does not say whose it is
fails here, unless it is listed below with why it is not an application's.
"""

from __future__ import annotations

import ast
import os
from pathlib import Path
from typing import Any

import pytest

from noust.core import fs as fs_module
from noust.core.appdir import releases as releases_module
from noust.core.appdir.releases import ReleaseManager
from noust.core.fs import RealFileSystem

SRC = Path(__file__).resolve().parents[1] / "src" / "noust"

#: ``(module, function)`` that make a link nobody's application serves, and why.
NOT_AN_APPLICATIONS = {
    ("core/fs.py", "symlink"): "the seam itself, which takes the owner it is given",
    ("core/fs.py", "_copy_link"): "a copy of a link, made as the copy's account (sudo-less copies)",
    ("core/utils.py", "create_symlink"): "a helper no application's directory is made with",
    ("deployers/helpers/site.py", "write_app_site"): "a site enabled in the web server's directory",
    ("deployers/migrate.py", "_rehearse"): "a rehearsal: the seam records it and makes nothing",
    ("managers/database/imports.py", "prepare"): "a dump named in root's scratch directory",
    ("managers/http3.py", "ensure_anchor"): "a site of the web server's own",
    ("managers/nginx_hash_bucket.py", "_write"): "a file of nginx's configuration",
    ("managers/runtimes.py", "_link_php_cli"): "a program in Noust's directory of runtimes",
    ("managers/self_restore.py", "_put_back"): "Noust's own files, put back after a restore",
    ("managers/source_manager.py", "_create_symlink"): (
        "a link an archive carries, in a tree handed over to the application afterwards"
    ),
    ("managers/unknown_hosts.py", "_install"): "a site of the web server's own",
    ("managers/unknown_hosts.py", "_put_back"): "a site of the web server's own",
    ("managers/unknown_hosts.py", "reset"): "a site of the web server's own",
    ("managers/waf.py", "ensure_anchor"): "a file of nginx's configuration",
    ("managers/webserver.py", "_context_main"): "a staged copy of the web server's configuration",
    ("managers/webserver.py", "enable_site"): "a site enabled in the web server's directory",
}


def _link_calls() -> set[tuple[str, str]]:
    """Every function that makes a link without saying whose it is."""
    found: set[tuple[str, str]] = set()
    for path in sorted(SRC.rglob("*.py")):
        module = path.relative_to(SRC).as_posix()
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(function):
                if not isinstance(node, ast.Call):
                    continue
                called = node.func
                name = (
                    called.attr if isinstance(called, ast.Attribute) else getattr(called, "id", "")
                )
                if name not in {"symlink", "symlink_to"}:
                    continue
                if not any(keyword.arg == "owner" for keyword in node.keywords):
                    found.add((module, function.name))
    return found


def test_every_link_says_whose_it_is_or_why_it_is_no_applications() -> None:
    found = _link_calls()

    assert found - set(NOT_AN_APPLICATIONS) == set(), "say owner= or list it with why"
    assert set(NOT_AN_APPLICATIONS) - found == set(), "no longer makes a link: take it off"


class _Seen(RealFileSystem):
    """A real filesystem that remembers the owner each link was given."""

    def __init__(self) -> None:
        self.owners: dict[str, tuple[int, int] | None] = {}

    def symlink(
        self,
        target: Path,
        link: Path,
        *,
        owner: tuple[int, int] | None = None,
        within: Path | None = None,
    ) -> None:
        self.owners[link.name] = owner
        super().symlink(target, link, owner=owner, within=within)


@pytest.fixture
def app(tmp_path: Path) -> Path:
    root = tmp_path / "apps" / "shop"
    (root / "releases").mkdir(parents=True)
    (root / "shared" / "storage").mkdir(parents=True)
    return root


def _release(root: Path, name: str = "20261218-120000-abcdef0") -> Path:
    release = root / "releases" / name
    release.mkdir()
    return release


def test_current_workers_and_colors_take_the_owner_of_the_release(
    app: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = (4242, 4343)
    monkeypatch.setattr(releases_module, "_owner_of", lambda path: owner)
    seen = _Seen()
    manager = ReleaseManager(app, fs=seen)
    release = _release(app)

    manager.activate(release)
    manager.point_workers(release)
    manager.point_color("blue", release, port=3001)

    assert seen.owners == {"current": owner, "workers": owner, "blue": owner}


def test_a_link_into_shared_takes_the_owner_of_shared_not_of_what_it_names(
    app: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = _release(app)
    asked: list[Path] = []

    def owner_of(path: Path) -> tuple[int, int]:
        asked.append(path)
        return (4242, 4343)

    monkeypatch.setattr(releases_module, "_owner_of", owner_of)
    seen = _Seen()

    ReleaseManager(app, fs=seen).link_shared(release, ["storage"])

    assert seen.owners == {"storage": (4242, 4343)}
    assert asked == [app / "shared"]


def test_the_owner_is_set_on_the_link_before_it_takes_its_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, Any]] = []
    monkeypatch.setattr(fs_module.os, "geteuid", lambda: 0)
    monkeypatch.setattr(
        fs_module.os,
        "chown",
        lambda path, uid, gid, *, dir_fd=None, follow_symlinks=True: calls.append(
            ("chown", (Path(path).name, uid, gid, follow_symlinks))
        ),
    )
    real_replace = os.replace
    monkeypatch.setattr(
        fs_module.os,
        "replace",
        lambda source, destination, **where: (
            calls.append(("replace", Path(destination).name)),
            real_replace(source, destination, **where),
        ),
    )
    (tmp_path / "target").mkdir()

    RealFileSystem().symlink(Path("target"), tmp_path / "current", owner=(7, 8))

    assert [kind for kind, _ in calls] == ["chown", "replace"]
    name, uid, gid, follow = calls[0][1]
    assert name.startswith("current.tmp-") and (uid, gid, follow) == (7, 8, False)
    assert os.readlink(tmp_path / "current") == "target"


def test_a_process_that_is_not_root_leaves_the_link_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fs_module.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(fs_module.os, "chown", lambda *args, **kwargs: pytest.fail("chowned"))

    RealFileSystem().symlink(Path("target"), tmp_path / "current", owner=(7, 8))

    assert os.readlink(tmp_path / "current") == "target"


def test_the_links_an_earlier_version_left_are_given_to_their_release(
    app: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``own_links``: the same targets, each link made again with the owner of what it leads into."""
    release = _release(app)
    other = _release(app, "20261217-120000-abcdef1")
    (app / "current").symlink_to("releases/" + release.name)
    (release / "storage").symlink_to("../../shared/storage")
    (other / "storage").symlink_to("../../shared/storage")
    (release / "public").mkdir()
    # Not Noust's: a link the repository or the application made.
    (release / "public" / "storage").symlink_to("../storage")
    mine = os.lstat(app / "current")
    stranger = (mine.st_uid + 1, mine.st_gid + 1)
    monkeypatch.setattr(releases_module, "_owner_of", lambda path: stranger)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(os, "chown", lambda *args, **kwargs: None)
    seen = _Seen()

    changed = ReleaseManager(app, fs=seen).own_links(["storage", "public/storage"])

    assert sorted(str(link.relative_to(app)) for link in changed) == [
        "current",
        f"releases/{other.name}/storage",
        f"releases/{release.name}/storage",
    ]
    assert os.readlink(app / "current") == f"releases/{release.name}"
    assert os.readlink(release / "storage") == "../../shared/storage"


@pytest.fixture
def chowned(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int, int]]:
    """Every chown asked for, as the inode it would change, its new owner and group; none is made."""
    calls: list[tuple[int, int, int]] = []

    def record(
        path: Any, uid: int, gid: int, *, dir_fd: int | None = None, follow_symlinks: bool = True
    ) -> None:
        found = os.stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
        calls.append((found.st_ino, uid, gid))

    monkeypatch.setattr(os, "chown", record)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    return calls


def _inode(path: Path) -> int:
    return os.lstat(path).st_ino


def test_a_persistent_directory_an_operator_put_as_root_is_given_to_the_owner_of_shared(
    app: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chowned: list[tuple[int, int, int]]
) -> None:
    """``own_shared``: the entry a release's link names, never through a link in its place."""
    shared = app / "shared"
    (shared / "storage" / "deep").mkdir()
    (shared / "uploads").symlink_to(tmp_path)
    (shared / "feed.xml").write_text("feed")
    (shared / "feed.xml").chmod(0o640)
    (shared / "twice.xml").write_text("twice")
    os.link(shared / "twice.xml", shared / "other-name.xml")
    os.mkfifo(shared / "pipe")
    (tmp_path / "inside").mkdir()
    monkeypatch.setattr(releases_module, "_owner_of", lambda path: (4242, 4343))
    asked = ["storage", "storage/deep", "uploads", "uploads/inside", "feed.xml", "twice.xml"]

    changed = ReleaseManager(app).own_shared([*asked, "pipe", "missing", "missing/a", "../out"])

    mine = [shared / "storage", shared / "storage" / "deep", shared / "feed.xml"]
    assert changed == mine
    assert chowned == [(_inode(path), 4242, 4343) for path in mine]
    assert (shared / "feed.xml").stat().st_mode & 0o777 == 0o640


def _swapped_for_a_link(monkeypatch: pytest.MonkeyPatch, directory: Path, outside: Path) -> None:
    """Swap a directory for a link to another the moment the change starts to open what it needs."""
    real_open, done = os.open, []

    def racing(path: Any, flags: int, *args: Any, **where: Any) -> int:
        if not done and str(path) != "/dev/null":
            done.append(path)
            directory.rename(directory.with_name("moved-away"))
            directory.symlink_to(outside)
        return real_open(path, flags, *args, **where)

    monkeypatch.setattr(os, "open", racing)


def test_a_directory_in_the_middle_swapped_for_a_link_leads_no_change_outside(
    app: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chowned: list[tuple[int, int, int]]
) -> None:
    """The account owns ``shared/``: it can swap ``a`` of ``a/b`` after it was looked at."""
    (app / "shared" / "a" / "b").mkdir(parents=True)
    outside = tmp_path / "etc"
    (outside / "b").mkdir(parents=True)
    monkeypatch.setattr(releases_module, "_owner_of", lambda path: (4242, 4343))
    _swapped_for_a_link(monkeypatch, app / "shared" / "a", outside)

    assert ReleaseManager(app).own_shared(["a/b"]) == []

    assert (app / "shared" / "a").is_symlink()
    assert _inode(outside / "b") not in [inode for inode, *_ in chowned]
    assert chowned == []


def test_a_directory_of_a_release_swapped_for_a_link_gets_no_link_made_outside(
    app: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chowned: list[tuple[int, int, int]]
) -> None:
    """``own_links`` makes ``public/storage`` again in the release, and nowhere else."""
    release = _release(app)
    (release / "public").mkdir()
    (release / "public" / "storage").symlink_to("../../../shared/public/storage")
    outside = tmp_path / "etc"
    outside.mkdir()
    (outside / "storage").write_text("not the application's")
    monkeypatch.setattr(releases_module, "_owner_of", lambda path: (4242, 4343))
    _swapped_for_a_link(monkeypatch, release / "public", outside)

    with pytest.raises(OSError, match="symbolic link"):
        ReleaseManager(app).own_links(["public/storage"])

    assert (outside / "storage").read_text() == "not the application's"
    assert os.listdir(outside) == ["storage"] and chowned == []


def test_a_mode_is_changed_only_below_the_tree_it_was_asked_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ``.env`` of a workspace, back to 0600 after the tree was handed over."""
    tree, outside = tmp_path / "tree", tmp_path / "etc"
    (tree / "api").mkdir(parents=True)
    outside.mkdir()
    for directory in (tree / "api", outside):
        (directory / ".env").write_text("A=1")
        (directory / ".env").chmod(0o644)
    RealFileSystem().chmod(tree / "api" / ".env", 0o600, within=tree)
    assert (tree / "api" / ".env").stat().st_mode & 0o777 == 0o600
    _swapped_for_a_link(monkeypatch, tree / "api", outside)

    with pytest.raises(OSError, match="symbolic link"):
        RealFileSystem().chmod(tree / "api" / ".env", 0o600, follow_symlinks=False, within=tree)

    assert (outside / ".env").stat().st_mode & 0o777 == 0o644


def test_nothing_is_made_again_by_a_process_that_is_not_root(
    app: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = _release(app)
    (app / "current").symlink_to("releases/" + release.name)
    monkeypatch.setattr(releases_module, "_owner_of", lambda path: (1, 1))
    monkeypatch.setattr(os, "geteuid", lambda: 1000)

    assert ReleaseManager(app).own_links() == []


def test_a_release_handed_over_after_it_was_activated_takes_current_with_it(
    app: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A restore, or a deploy hook run in the sandbox, hands the active release over afterwards."""
    from noust.core.appdir.permissions import hand_over_tree
    from noust.core.logger import Logger
    from noust.core.runner import FakeRunner

    release = _release(app)
    (app / "current").symlink_to("releases/" + release.name)
    mine = os.lstat(app / "current")
    handed = (mine.st_uid + 1, mine.st_gid + 1)
    monkeypatch.setattr(releases_module, "_owner_of", lambda path: handed)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(os, "chown", lambda *args, **kwargs: None)
    seen = _Seen()

    for tree in (release, app / "shared"):
        hand_over_tree(
            tree, user="www-data", group="www-data", runner=FakeRunner(), fs=seen, logger=Logger()
        )

    assert seen.owners == {"current": handed}
    assert os.readlink(app / "current") == f"releases/{release.name}"
