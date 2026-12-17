# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The monitor can write the store wherever it is (item 229).

The monitor's unit runs with ``ProtectSystem=strict``: the only places it may write are the ones the
unit names, and ``StateDirectory=`` names ``/var/lib/noust``. A server whose store never left
``~/.local/share/noust`` (which :mod:`noust.core.store` keeps using, rightly, because it is where the
inventory is) had a monitor that could not write it: "OSError: [Errno 30] Read-only file system",
over and over. The unit is written knowing where the store is and opens that directory, and no more
(SQLite's write-ahead log needs the directory, not only the file), and ``noust setup doctor`` names a
unit written before that cannot. No store is moved.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from noust.core import paths
from noust.managers import setup_doctor
from noust.managers.store_location import StoreLocation
from noust.monitor import unit_paths
from noust.monitor.process_monitor import ProcessMonitor

STATE = Path("/var/lib/noust")
USER_STORE = Path("/root/.local/share/noust/noust.db")


@pytest.fixture
def noust_binary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    binary = tmp_path / "bin" / "noust"
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", str(binary.parent))
    return binary


def unit_for(store: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """The unit as it is written on a server whose store is ``store``."""
    monkeypatch.setattr(paths, "state_dir", lambda: STATE)
    monkeypatch.setattr(
        "noust.monitor.process_monitor.get_store", lambda: _StoreAt(store), raising=True
    )
    return ProcessMonitor(verbose=False)._unit_content()


class _StoreAt:
    def __init__(self, path: Path) -> None:
        self.db_path = path


def read_write_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("ReadWritePaths=")]


@pytest.mark.usefixtures("noust_binary")
class TestTheUnitThatIsWrittenNow:
    def test_a_store_in_the_users_directory_is_opened_to_the_monitor(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        text = unit_for(USER_STORE, monkeypatch)

        lines = read_write_lines(text)
        assert f"ReadWritePaths=-{USER_STORE.parent}" in lines
        # The directory, because SQLite's -wal and -shm files are made beside the file.
        assert str(USER_STORE) not in "".join(lines)

    def test_it_opens_that_directory_and_no_more(self, monkeypatch: pytest.MonkeyPatch) -> None:
        text = unit_for(USER_STORE, monkeypatch)

        opened = [path for line in read_write_lines(text) for path in line.split("=", 1)[1].split()]
        assert sorted(opened) == sorted([f"-{paths.config_dir()}", f"-{USER_STORE.parent}"])
        assert "ProtectHome=read-only" in text.splitlines()
        assert "ProtectSystem=strict" in text.splitlines()

    def test_a_store_in_the_state_directory_adds_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        text = unit_for(STATE / "noust.db", monkeypatch)

        assert read_write_lines(text) == [f"ReadWritePaths=-{paths.config_dir()}"]

    def test_a_directory_a_unit_cannot_carry_is_left_out_and_not_half_written(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        text = unit_for(Path("/home/some one/%h/noust.db"), monkeypatch)

        assert read_write_lines(text) == [f"ReadWritePaths=-{paths.config_dir()}"]


class TestWhatAUnitOpens:
    @pytest.mark.parametrize(
        ("line", "opened"),
        [
            ("ReadWritePaths=-/etc/noust", ["/etc/noust"]),
            ("ReadWritePaths=/a +/b -/c", ["/a", "/b", "/c"]),
            ("ReadWritePaths=", []),
        ],
    )
    def test_the_paths_of_a_line_are_read_without_systemds_prefixes(
        self, line: str, opened: list[str]
    ) -> None:
        text = f"[Service]\n{line}\nStateDirectory=noust\n"

        assert [str(p) for p in unit_paths.opened_paths(text)] == opened

    def test_the_state_directory_is_opened_by_its_own_directive(self) -> None:
        text = "[Service]\nStateDirectory=noust\nProtectSystem=strict\n"

        assert unit_paths.lets_write(text, STATE, state=STATE) is True

    def test_a_directory_below_one_that_is_opened_is_opened(self) -> None:
        text = "[Service]\nReadWritePaths=-/root/.local\nProtectSystem=strict\n"

        assert unit_paths.lets_write(text, USER_STORE.parent, state=STATE) is True

    def test_a_unit_that_names_other_paths_does_not_let_write_here(self) -> None:
        text = "[Service]\nReadWritePaths=-/etc/noust\nStateDirectory=noust\nProtectSystem=strict\n"

        assert unit_paths.lets_write(text, USER_STORE.parent, state=STATE) is False

    def test_a_unit_that_protects_nothing_lets_write_anywhere(self) -> None:
        # An operator's own unit, or a very old one: nothing to say about what it never closed.
        assert unit_paths.lets_write("[Service]\nExecStart=/x\n", USER_STORE.parent, state=STATE)


class TestTheDoctor:
    @pytest.fixture
    def systemd_dir(self, tmp_path: Path) -> Path:
        path = tmp_path / "system"
        path.mkdir()
        return path

    OLD = (
        "[Service]\nExecStart=/usr/bin/noust monitor run\nProtectSystem=strict\n"
        "ProtectHome=read-only\nStateDirectory=noust\nReadWritePaths=-/etc/noust\n"
    )

    def outside(self) -> StoreLocation:
        return StoreLocation(USER_STORE, STATE)

    def test_a_unit_written_before_is_named_with_the_command_that_writes_it_again(
        self, systemd_dir: Path
    ) -> None:
        (systemd_dir / f"{paths.MONITOR_UNIT}.service").write_text(self.OLD)

        section = setup_doctor.store_section(self.outside(), systemd_dir)

        assert section is not None and section.key == "store"
        [moved, monitor] = [i for i in section.items if i.coded]
        assert moved.coded is not None and moved.coded.code == "doctor.store.outside"
        assert monitor.status == "warn"
        assert monitor.fix == "noust monitor install"
        assert monitor.coded is not None
        assert monitor.coded.code == "doctor.store.monitor_closed"
        assert dict(monitor.coded.params) == {
            "unit": paths.MONITOR_UNIT,
            "directory": str(USER_STORE.parent),
        }
        assert (
            str(USER_STORE.parent) in monitor.text and "noust monitor install" not in monitor.text
        )

    def test_a_unit_that_already_opens_the_directory_is_not_named(self, systemd_dir: Path) -> None:
        (systemd_dir / f"{paths.MONITOR_UNIT}.service").write_text(
            self.OLD + f"ReadWritePaths=-{USER_STORE.parent}\n"
        )

        section = setup_doctor.store_section(self.outside(), systemd_dir)

        assert section is not None
        assert [i.coded.code for i in section.items if i.coded] == ["doctor.store.outside"]

    def test_no_unit_is_no_finding_a_monitor_never_installed(self, systemd_dir: Path) -> None:
        section = setup_doctor.store_section(self.outside(), systemd_dir)

        assert section is not None
        assert [i.coded.code for i in section.items if i.coded] == ["doctor.store.outside"]

    def test_a_store_where_a_server_keeps_it_needs_no_word_about_the_monitor(
        self, systemd_dir: Path
    ) -> None:
        (systemd_dir / f"{paths.MONITOR_UNIT}.service").write_text(self.OLD)

        assert (
            setup_doctor.store_section(StoreLocation(STATE / "noust.db", STATE), systemd_dir)
            is None
        )
