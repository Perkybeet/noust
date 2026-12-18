# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A log Noust writes by itself goes to that file or to none, and its directory is root's.

``noust web start -d`` writes the console's output to ``web.log`` in Noust's log directory. The
file is opened by :func:`noust.core.logsafe.open_log`, which judges what it opened; the Debian
package gives the directory the owner the RPM and ``noust setup init`` give it.
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from typing import Any

import pytest

from noust.core import paths
from noust.core.logger import Logger
from noust.core.logsafe import open_log
from noust.managers import console_service
from noust.web.auth import SecurityConfig
from tests.support.console_patch_support import patch_console

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def elsewhere(tmp_path: Path) -> Path:
    path = tmp_path / "elsewhere"
    path.write_text("what it holds\n")
    return path


def _link(log: Path, elsewhere: Path) -> None:
    log.symlink_to(elsewhere)


def _dangling_link(log: Path, elsewhere: Path) -> None:
    log.symlink_to(elsewhere.with_name("not-there-yet"))


def _second_name(log: Path, elsewhere: Path) -> None:
    os.link(elsewhere, log)


def _pipe(log: Path, elsewhere: Path) -> None:
    os.mkfifo(log)


def _directory(log: Path, elsewhere: Path) -> None:
    log.mkdir()


IMPOSTORS = [_link, _dangling_link, _second_name, _pipe, _directory]


class TestOpeningALog:
    def test_it_is_made_and_then_written_after_what_it_holds(self, tmp_path: Path) -> None:
        log = tmp_path / "web.log"
        for line in ("one\n", "two\n"):
            with open_log(log) as handle:
                handle.write(line)
        assert log.read_text() == "one\ntwo\n"
        assert not stat.S_IMODE(log.stat().st_mode) & 0o022

    @pytest.mark.parametrize("impostor", IMPOSTORS)
    def test_what_is_not_a_file_of_its_own_is_never_written(
        self, tmp_path: Path, elsewhere: Path, impostor: Any
    ) -> None:
        log = tmp_path / "web.log"
        impostor(log, elsewhere)

        with pytest.raises(OSError):
            open_log(log)

        assert elsewhere.read_text() == "what it holds\n"
        assert not elsewhere.with_name("not-there-yet").exists()

    def test_a_logger_with_a_file_opens_it_the_same_way(
        self, tmp_path: Path, elsewhere: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        linked, plain = tmp_path / "linked.log", tmp_path / "plain.log"
        linked.symlink_to(elsewhere)

        Logger(log_file=linked).info("said")
        Logger(log_file=plain).info("said")

        assert elsewhere.read_text() == "what it holds\n"
        assert "said" in plain.read_text()


class TestTheBackgroundConsole:
    @pytest.mark.parametrize("impostor", IMPOSTORS)
    def test_it_does_not_start_over_a_log_that_is_not_its_own(
        self,
        tmp_path: Path,
        elsewhere: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        impostor: Any,
    ) -> None:
        """And it says so in the terminal, before it retires the token the operator holds."""
        logs = tmp_path / "log"
        logs.mkdir()
        impostor(logs / "web.log", elsewhere)
        monkeypatch.setattr(paths, "LOG_DIR", logs)
        monkeypatch.setattr(os, "fork", lambda: pytest.fail("it started"))
        patch_console(monkeypatch, "_issue_token", lambda config: pytest.fail("a token was issued"))

        code = console_service._start_daemon(
            SecurityConfig(host="127.0.0.1", port=8081), verbose=False
        )

        assert code == 1
        assert str(logs / "web.log") in capsys.readouterr().out
        assert elsewhere.read_text() == "what it holds\n"

    def test_it_starts_over_the_one_it_had(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        logs = tmp_path / "log"
        logs.mkdir()
        (logs / "web.log").write_text("yesterday\n")
        monkeypatch.setattr(paths, "LOG_DIR", logs)
        monkeypatch.setattr(os, "fork", lambda: 4321)

        code = console_service._start_daemon(
            SecurityConfig(host="127.0.0.1", port=8081), verbose=False, issue_token=False
        )

        assert code == 0
        assert (logs / "web.log").read_text() == "yesterday\n"


class TestTheDirectory:
    def test_the_debian_package_gives_it_to_root_and_to_nobody_else(self) -> None:
        text = (ROOT / "obs" / "debian.postinst").read_text()
        owners = re.findall(r"chown (?:-\S+ )*(\S+) /var/log/noust\b", text)
        modes = re.findall(r"chmod (?:-\S+ )*(\S+) /var/log/noust\b", text)

        assert owners == ["root:root"]
        assert [int(mode, 8) & 0o022 for mode in modes] == [0]

    def test_neither_package_puts_another_account_in_it(self) -> None:
        for name in ("obs/debian.postinst", "obs/debian.rules", "rpm/noust.spec"):
            for line in (ROOT / name).read_text().splitlines():
                if "/var/log/noust" in line and not line.lstrip().startswith("#"):
                    assert not re.search(r"www-data|nginx|apache|noust:|:noust|%attr", line), line


#: Who appends to a file by its name, and why a link cannot be there: each of these writes in the
#: state directory, which is root's and closed (0700).
APPENDS_IN_THE_STATE_DIRECTORY = {
    "src/noust/deployers/recorder.py",
    "src/noust/web/job_reconcile.py",
    "src/noust/web/jobs.py",
}


def test_no_other_code_appends_to_a_file_by_its_name() -> None:
    """``open(path, "a")`` follows a link: a log is opened with ``open_log``."""
    append = re.compile(r"""\bopen\((?:[^()]*,\s*)?(?:mode=)?["']a[bt+]?["']""")
    found = {
        str(path.relative_to(ROOT))
        for path in (ROOT / "src" / "noust").rglob("*.py")
        if any(
            append.search(line) and "os.fdopen(" not in line
            for line in path.read_text(encoding="utf-8").splitlines()
        )
    }
    assert found == APPENDS_IN_THE_STATE_DIRECTORY
