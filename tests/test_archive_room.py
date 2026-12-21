# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
An archive unpacks into the room its filesystem has, less a margin, and no more.

A 200 KB archive of zeros declares 200 MB, and its size limit (a backup's 256 GiB) says what Noust is
willing to unpack, not what the disk holds. Every extraction goes through
:func:`noust.managers.source_manager.extract_archive`, which counts each member by its header before a
byte of it is written: the filesystem never fills past :mod:`noust.managers.archive_room`'s margin.
A MongoDB dump's tarball goes through the same extractor, with no owner, setuid bit or link out of it.
"""

from __future__ import annotations

import ast
import gzip
import io
import shutil
import stat
import tarfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from noust.core.exceptions import DatabaseBackupError, SourceError
from noust.managers import archive_room
from noust.managers.source_manager import extract_archive

MB = 1024**2
GB = 1024**3


def bomb(path: Path, members: int = 1, size: int = 200 * MB) -> Path:
    """A gzipped tar of zeros: a few hundred kilobytes that declare ``members * size`` bytes."""
    with tarfile.open(path, "w:gz") as tar:
        for number in range(members):
            info = tarfile.TarInfo(f"payload/zeros-{number}")
            info.size = size
            tar.addfile(info, _Zeros(size))
    return path


class _Zeros(io.RawIOBase):
    def __init__(self, size: int) -> None:
        self.left = size

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        count = min(len(buffer), self.left)
        buffer[:count] = bytes(count)
        self.left -= count
        return count


def disk(monkeypatch: pytest.MonkeyPatch, *, free: int, total: int = 100 * GB) -> None:
    usage = SimpleNamespace(total=total, used=total - free, free=free)
    monkeypatch.setattr(archive_room.shutil, "disk_usage", lambda path: usage)


def written(root: Path) -> int:
    return sum(path.stat().st_size for path in root.rglob("*") if path.is_file())


class TestTheRoom:
    def test_the_margin_is_a_twentieth_and_at_most_a_gigabyte(self) -> None:
        assert archive_room.margin(10 * GB) == 10 * GB // 20
        assert archive_room.margin(500 * GB) == GB

    def test_an_archive_past_the_room_is_refused_before_the_member_that_does_not_fit(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        archive = bomb(tmp_path / "bomb.tar.gz", members=3, size=4 * MB)
        disk(monkeypatch, free=GB + 10 * MB)

        with pytest.raises(SourceError) as refused:
            extract_archive(archive, tmp_path / "out", max_total_bytes=256 * GB)

        assert "does not fit" in refused.value.message
        assert "zeros-2" in refused.value.message
        assert written(tmp_path / "out") == 8 * MB

    def test_the_header_is_counted_before_a_byte_of_its_member_is_written(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        archive = bomb(tmp_path / "bomb.tar.gz", size=200 * MB)
        disk(monkeypatch, free=GB + 64 * MB)

        with pytest.raises(SourceError, match="does not fit"):
            extract_archive(archive, tmp_path / "out", max_total_bytes=256 * GB)

        assert written(tmp_path / "out") == 0
        assert archive.stat().st_size < MB

    def test_what_fits_is_extracted(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        archive = bomb(tmp_path / "small.tar.gz", size=MB)
        disk(monkeypatch, free=GB + 2 * MB)

        extract_archive(archive, tmp_path / "out")

        assert written(tmp_path / "out") == MB

    def test_a_filesystem_that_cannot_be_measured_leaves_the_archive_s_own_limit(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def unmeasurable(path: Any) -> Any:
            raise OSError("no statfs here")

        monkeypatch.setattr(archive_room.shutil, "disk_usage", unmeasurable)
        archive = bomb(tmp_path / "small.tar.gz", size=MB)

        extract_archive(archive, tmp_path / "out")
        with pytest.raises(SourceError, match="expands past"):
            extract_archive(archive, tmp_path / "again", max_total_bytes=MB // 2)


@contextmanager
def _no_credentials() -> Iterator[list[str]]:
    yield []


def mongo_dump(path: Path, *, link: str | None = None, setuid: bool = False) -> Path:
    with tarfile.open(path, "w:gz") as tar:
        for name in ("shop", "shop/orders.bson"):
            info = tarfile.TarInfo(name)
            if name == "shop":
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                tar.addfile(info)
                continue
            data = b"\x05\x00\x00\x00\x00"
            info.size = len(data)
            info.mode = 0o4755 if setuid else 0o644
            info.uid = 0
            tar.addfile(info, io.BytesIO(data))
        if link is not None:
            info = tarfile.TarInfo("shop/customers.bson")
            info.type = tarfile.SYMTYPE
            info.linkname = link
            tar.addfile(info)
    return path


class TestAMongoDBDump:
    @pytest.fixture
    def mongo(self, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
        from noust.managers.database.mongodb import MongoDBManager

        manager = MongoDBManager()
        seen = SimpleNamespace(calls=[], trees=[], manager=manager)

        def run(argv: list[str], **kwargs: Any) -> Any:
            seen.calls.append(list(argv))
            if argv and argv[0] == "mongorestore":
                tree = Path(argv[-1])
                seen.trees.append(
                    {
                        str(path.relative_to(tree)): (
                            "link" if path.is_symlink() else stat.S_IMODE(path.lstat().st_mode)
                        )
                        for path in tree.rglob("*")
                    }
                )
            return SimpleNamespace(success=True, stdout="", stderr="")

        monkeypatch.setattr(manager, "_exec", run)
        monkeypatch.setattr(manager, "_tool_credentials", _no_credentials)
        return seen

    def test_it_is_unpacked_by_the_extractor_and_never_by_tar(
        self, mongo: SimpleNamespace, tmp_path: Path
    ) -> None:
        mongo.manager._load_backup("shop", mongo_dump(tmp_path / "shop.tar.gz", setuid=True))

        assert not [call for call in mongo.calls if call and call[0] == "tar"]
        (restore,) = [call for call in mongo.calls if call[0] == "mongorestore"]
        assert mongo.trees == [{"orders.bson": 0o755}]
        assert restore[-1].endswith("/shop")

    def test_a_link_out_of_the_dump_is_refused_before_mongorestore_reads_it(
        self, mongo: SimpleNamespace, tmp_path: Path
    ) -> None:
        dump = mongo_dump(tmp_path / "shop.tar.gz", link="/var/backups/noust/other/orders.bson")

        with pytest.raises(DatabaseBackupError, match="extract"):
            mongo.manager._load_backup("shop", dump)

        assert not [call for call in mongo.calls if call[0] == "mongorestore"]

    def test_a_bomb_is_held_to_the_room(
        self, mongo: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        disk(monkeypatch, free=GB + 50 * MB)

        with pytest.raises(DatabaseBackupError) as refused:
            mongo.manager._load_backup("shop", bomb(tmp_path / "shop.tar.gz", size=200 * MB))

        assert "does not fit" in (refused.value.details or "")
        assert not [call for call in mongo.calls if call[0] == "mongorestore"]


class TestWhatAProgramExtracts:
    def test_is_refused_before_it_starts_when_it_does_not_fit(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        disk(monkeypatch, free=GB + 10 * MB)

        with pytest.raises(DatabaseBackupError, match="does not fit"):
            archive_room.require_room_for(
                bomb(tmp_path / "base.tar.gz", size=200 * MB), tmp_path, error=DatabaseBackupError
            )
        archive_room.require_room_for(bomb(tmp_path / "small.tar.gz", size=MB), tmp_path)

    def test_a_postgresql_base_backup_is_held_to_it(self) -> None:
        source = Path(__file__).resolve().parent.parent / "src" / "noust"
        text = (source / "managers" / "database" / "pitr.py").read_text(encoding="utf-8")

        assert "archive_room.require_room_for(readable, data, error=DatabaseBackupError)" in text


def test_no_archive_is_extracted_by_tar_as_root() -> None:
    """A tar extraction through the runner is one of these, each with why; the rest use the extractor."""
    allowed = {
        # A commit of the application's own repository, which git wrote.
        "managers/source_manager.py",
        # Railpack's release, whose archive is checked against its digest first.
        "managers/railpack.py",
        # A PostgreSQL base backup, as the engine's account (no owner, no setuid of root), after
        # its declared size is held to the room.
        "managers/database/pitr.py",
    }
    source = Path(__file__).resolve().parent.parent / "src" / "noust"
    found = set()
    for path in sorted(source.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.List) or not node.elts:
                continue
            words = [e.value for e in node.elts if isinstance(e, ast.Constant)]
            flags = [word for word in words[1:] if isinstance(word, str) and word.startswith("-")]
            short = [flag for flag in flags if not flag.startswith("--")]
            if words[:1] == ["tar"] and ("--extract" in flags or any("x" in f for f in short)):
                found.add(str(path.relative_to(source)))

    assert found <= allowed, f"extract with extract_archive instead: {sorted(found - allowed)}"


def test_the_bomb_is_small() -> None:
    raw = io.BytesIO()
    with gzip.GzipFile(fileobj=raw, mode="wb") as packed:
        shutil.copyfileobj(_Zeros(8 * MB), packed)
    assert len(raw.getvalue()) < 64 * 1024
