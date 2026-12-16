# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The installer waits for the lock another package manager holds (item 208).

A new server runs its own updates in its first minutes and holds apt's locks; an installer that
fails at once because of it fails the first thing a person tries. ``DPkg::Lock::Timeout`` covers
the dpkg lock; the lists' lock, which ``apt-get update`` takes, it does not cover (measured on
apt 2.4 and 2.6: the update fails at once with or without the option), so the installer asks
again while that is the only thing wrong. zypper has ``ZYPP_LOCK_TIMEOUT`` (found in libzypp of
Leap 15.6 and 16.0), and dnf waits by itself.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.support.installer_shell import (
    DESCRIBED_SERVER,
    INSTALLER,
    Shell,
    apt_calls,
    dry_run,
    new_shell,
)

pytestmark = pytest.mark.allow_subprocess


@pytest.fixture
def shell(tmp_path: Path) -> Shell:
    """A directory of programs that answer, and nothing else."""
    return new_shell(tmp_path / "machine")


LOCK_ERROR = "E: Could not get lock /var/lib/apt/lists/lock. It is held by process 612 (apt-get)"


def test_every_apt_get_call_waits_for_the_dpkg_lock(shell: Shell) -> None:
    shell.program("apt-get", "exit 0")

    done = shell.run(
        f"{DESCRIBED_SERVER}\nT_FAMILY=apt\npkg_install nginx git\napt_get install -y curl\n"
    )

    assert done.returncode == 0, done.stderr
    assert apt_calls(shell) == [
        "apt-get -o DPkg::Lock::Timeout=900 install -y nginx git",
        "apt-get -o DPkg::Lock::Timeout=900 install -y curl",
    ]


def test_the_wait_is_a_number_of_seconds_the_operator_can_change(shell: Shell) -> None:
    shell.program("apt-get", "exit 0")

    shell.run(f"{DESCRIBED_SERVER}\napt_get install -y nginx\n", env={"NOUST_LOCK_WAIT": "45"})

    assert apt_calls(shell) == ["apt-get -o DPkg::Lock::Timeout=45 install -y nginx"]


def test_apt_get_is_called_without_questions(shell: Shell) -> None:
    shell.program("apt-get", 'echo "$DEBIAN_FRONTEND" >"$STATE/frontend"')

    shell.run(f"{DESCRIBED_SERVER}\napt_get install -y nginx\n")

    assert (shell.state / "frontend").read_text().strip() == "noninteractive"


def test_apt_get_update_is_asked_again_while_only_the_lock_is_held(shell: Shell) -> None:
    # DPkg::Lock::Timeout does not cover this lock: apt-get update fails at once with or without it
    # (measured on apt 2.4 and 2.6), so the installer waits itself.
    shell.program(
        "apt-get",
        'n=$(cat "$STATE/n" 2>/dev/null || echo 0); n=$((n + 1)); echo $n >"$STATE/n"\n'
        f'if [ "$n" -lt 3 ]; then echo "{LOCK_ERROR}" >&2; exit 100; fi',
    )

    done = shell.run(f"{DESCRIBED_SERVER}\napt_update\n")

    assert done.returncode == 0, done.stderr
    assert len(apt_calls(shell)) == 3
    assert all("DPkg::Lock::Timeout=900" in call for call in apt_calls(shell))
    assert "Another program holds apt's lock" in done.stdout
    assert "waiting up to 900s" in done.stdout
    # The wait said it once; apt's own complaint is not repeated at every try.
    assert "Could not get lock" not in done.stderr


def test_apt_get_update_that_fails_for_another_reason_is_not_asked_again(shell: Shell) -> None:
    shell.program("apt-get", 'echo "E: Failed to fetch http://x 404" >&2; exit 100')

    done = shell.run(f"{DESCRIBED_SERVER}\napt_update\n")

    assert done.returncode == 1
    assert len(apt_calls(shell)) == 1
    assert "Failed to fetch" in done.stderr


def test_the_wait_for_the_lists_lock_has_an_end(shell: Shell) -> None:
    shell.program("apt-get", f'echo "{LOCK_ERROR}" >&2; exit 100')

    done = shell.run(f"{DESCRIBED_SERVER}\napt_update\n", env={"NOUST_LOCK_WAIT": "10"})

    assert done.returncode == 1
    # Every five seconds, and the sleep is not waited for here: the end is the count.
    assert len(apt_calls(shell)) == 3
    # When the wait ends apt's own words are given, once.
    assert done.stderr.count("Could not get lock") == 1


def test_a_lock_message_is_read_in_english_whatever_the_locale(shell: Shell) -> None:
    shell.program("apt-get", 'echo "$LC_ALL" >"$STATE/locale"; exit 0')

    shell.run(f"{DESCRIBED_SERVER}\napt_update\n", env={"LANG": "es_ES.UTF-8"})

    assert (shell.state / "locale").read_text().strip() == "C"


def test_zypper_waits_for_its_lock_in_every_call(shell: Shell) -> None:
    shell.program("zypper", 'echo "$ZYPP_LOCK_TIMEOUT" >>"$STATE/zypp"')

    shell.run(f"{DESCRIBED_SERVER}\nT_FAMILY=zypper\npkg_install nginx\n")

    assert (shell.state / "zypp").read_text().split() == ["900"]


def test_zypper_repository_calls_wait_too(shell: Shell) -> None:
    text = INSTALLER.read_text(encoding="utf-8")
    section = text[text.index("setup_zypper_repository() {") :]
    section = section[: section.index("\n}\n")]

    # Set, and exported, before the first zypper that takes the lock.
    assert 'ZYPP_LOCK_TIMEOUT="$LOCK_WAIT"' in section
    assert "export ZYPP_LOCK_TIMEOUT" in section
    assert section.index("export ZYPP_LOCK_TIMEOUT") < section.index("zypper --non-interactive")


def test_no_package_manager_is_called_around_the_wait() -> None:
    text = INSTALLER.read_text(encoding="utf-8")
    bodies = []
    for name in ("apt_get", "apt_update"):
        start = text.index(f"\n{name}() {{")
        bodies.append(text[start : text.index("\n}\n", start)])
    code = text
    for body in bodies:
        code = code.replace(body, "")
    commands = [
        line.strip()
        for line in code.splitlines()
        if re.match(r"\s*(run\s+)?(env\s+\S+\s+)*apt-get\b", line)
    ]

    assert commands == []


def test_the_installer_documents_the_wait() -> None:
    text = INSTALLER.read_text(encoding="utf-8")

    assert "NOUST_LOCK_WAIT" in text.split("set -eu")[0]


def test_the_wait_for_the_lock_must_be_a_number(tmp_path: Path) -> None:
    done = dry_run(tmp_path, env={"NOUST_LOCK_WAIT": "soon"})

    assert done.returncode == 2
    assert "NOUST_LOCK_WAIT is a number of seconds" in done.stderr


def test_the_help_says_how_long_the_installer_waits(tmp_path: Path) -> None:
    done = dry_run(tmp_path, "--help")

    assert "NOUST_LOCK_WAIT" in done.stdout
