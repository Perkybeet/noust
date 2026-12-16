# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
``install.sh --method pip`` asks for what the system needs to make a virtual environment.

On a clean Debian or Ubuntu the venv module is part of ``python3`` and what puts pip into the
environment (ensurepip) is in ``python3-venv``, which the installer used to ask for only when
``python3`` itself was missing: the method failed with "ensurepip is not available".
"""

from __future__ import annotations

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


# ---------------------------------------------------------------------------
# --method pip on a system without ensurepip
# ---------------------------------------------------------------------------

PYTHON = r"""
case "$*" in
  "-m venv "*)
    if [ -f "$STATE/venv-works" ]; then
      mkdir -p "$3/bin"; : >"$3/bin/pip"; chmod +x "$3/bin/pip"; exit 0
    fi
    echo "The virtual environment was not created successfully because ensurepip is not available." >&2
    exit 1
    ;;
  *"sys.version_info"*) echo "3.11" ;;
esac
"""


def pip_shell(shell: Shell, *, works_after: tuple[str, ...] = ("python3-venv",)) -> Shell:
    shell.program("python3", PYTHON)
    wanted = " ".join(works_after)
    shell.program(
        "apt-get",
        f'case "$*" in *install*) for want in {wanted}; do '
        f'case "$*" in *"$want"*) : >"$STATE/venv-works" ;; esac; done ;; esac',
    )
    return shell


def test_a_python_that_can_make_its_environment_is_used_as_it_is(shell: Shell) -> None:
    pip_shell(shell)
    (shell.state / "venv-works").write_text("")

    done = shell.run(f"{DESCRIBED_SERVER}\nT_FAMILY=apt\nensure_venv_support python3\n")

    assert done.returncode == 0, done.stderr
    assert apt_calls(shell) == []


def test_a_debian_without_ensurepip_gets_what_makes_the_environment(shell: Shell) -> None:
    pip_shell(shell)

    done = shell.run(f"{DESCRIBED_SERVER}\nT_FAMILY=apt\nensure_venv_support python3\n")

    assert done.returncode == 0, done.stderr
    assert apt_calls(shell) == [
        "apt-get -o DPkg::Lock::Timeout=900 update",
        "apt-get -o DPkg::Lock::Timeout=900 install -y python3-venv python3-pip",
    ]
    assert "ensurepip" not in done.stderr


def test_a_python_of_its_own_gets_its_own_venv_package(shell: Shell) -> None:
    pip_shell(shell, works_after=("python3.11-venv",))

    done = shell.run(f"{DESCRIBED_SERVER}\nT_FAMILY=apt\nensure_venv_support python3\n")

    assert done.returncode == 0, done.stderr
    assert apt_calls(shell)[-1] == ("apt-get -o DPkg::Lock::Timeout=900 install -y python3.11-venv")


def test_a_system_that_still_cannot_is_told_the_command_and_not_left_half_done(
    shell: Shell,
) -> None:
    pip_shell(shell, works_after=("never",))

    done = shell.run(f"{DESCRIBED_SERVER}\nT_FAMILY=apt\nensure_venv_support python3\n")

    assert done.returncode == 1
    assert "still cannot make a virtual environment" in done.stderr
    assert "apt-get install python3-venv python3-pip" in done.stderr


def test_dnf_and_zypper_ask_for_pip(shell: Shell) -> None:
    shell.program("python3", PYTHON)
    shell.program("dnf", ': >"$STATE/venv-works"')
    shell.program("zypper", ': >"$STATE/venv-works"')

    shell.run(f"{DESCRIBED_SERVER}\nT_FAMILY=dnf\nensure_venv_support python3\n")
    (shell.state / "venv-works").unlink()
    shell.run(
        f"{DESCRIBED_SERVER}\nT_FAMILY=zypper\nT_PYTHON=python311\nensure_venv_support python3\n"
    )

    calls = shell.calls()
    assert "dnf install -y python3-pip" in calls
    assert "zypper --non-interactive install python311-pip" in calls


def test_the_installer_makes_its_environment_after_asking_for_what_it_needs() -> None:
    text = INSTALLER.read_text(encoding="utf-8")
    body = text[text.index("install_with_pip() {") :]
    body = body[: body.index("\n}\n")]

    assert body.index("ensure_venv_support") < body.index('-m venv "$VENV_DIR"')


def test_the_dry_run_of_the_pip_method_says_it_would_ask_for_the_modules(tmp_path: Path) -> None:
    done = dry_run(tmp_path, "--method", "pip", "--force")

    assert "the venv and pip modules of that Python" in done.stdout + done.stderr
