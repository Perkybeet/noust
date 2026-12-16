# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The installer's functions run for real, on a directory of programs that only answer.

``install.sh`` ends by running ``main``; a test that wants one function (what it does about a lock,
about a console that does not answer) reads the script without that last line, sources it and calls
the function, with ``PATH`` pointing at a directory of scripts written for the test. Every program
the installer might run is one of those scripts and records its argv, so what the installer asks of
the system is read back instead of done, and a program the test did not write cannot be reached.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

INSTALLER = Path(__file__).resolve().parent.parent.parent / "packaging" / "install.sh"

#: Programs the script needs from the system that no test replaces.
SYSTEM_PROGRAMS = (
    "sh",
    "sed",
    "grep",
    "head",
    "tr",
    "cat",
    "rm",
    "mkdir",
    "mktemp",
    "chmod",
    "dirname",
    "basename",
    "printf",
    "cut",
    "uname",
    "touch",
    "test",
    "env",
    "true",
    "false",
)


@dataclass
class Shell:
    """
    A directory of programs for the installer to find, and the way to run it with them.

    Attributes:
        root: Where the programs, their log and their state live.
    """

    root: Path
    programs: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.bin = self.root / "bin"
        self.state = self.root / "state"
        self.log = self.root / "calls.log"
        self.bin.mkdir()
        self.state.mkdir()
        self.log.write_text("")
        for name in SYSTEM_PROGRAMS:
            found = shutil.which(name)
            if found and not (self.bin / name).exists():
                (self.bin / name).symlink_to(found)
        # Time is not waited for: the installer's pauses are the ones a real machine needs.
        self.program("sleep", "exit 0")

    def program(self, name: str, body: str) -> None:
        """
        Write a program that records its argv and then does ``body``.

        Args:
            name: What the installer calls it.
            body: Shell for after the record; ``$LOG`` and ``$STATE`` name the log and the state.
        """
        script = self.bin / name
        if script.is_symlink():
            script.unlink()
        script.write_text(
            "#!/bin/sh\n"
            f'LOG="{self.log}"\n'
            f'STATE="{self.state}"\n'
            f'printf \'%s %s\\n\' "$(basename "$0")" "$*" >>"$LOG"\n'
            f"{body}\n"
        )
        script.chmod(script.stat().st_mode | stat.S_IXUSR)

    def calls(self) -> list[str]:
        """Every program run, each as ``name arguments``, in order."""
        return [line.rstrip() for line in self.log.read_text().splitlines()]

    def run(
        self,
        driver: str,
        *,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """
        Run ``driver`` after sourcing the installer, with only this directory on ``PATH``.

        Args:
            driver: Shell that calls the installer's functions.
            env: Variables the installer reads (``NOUST_LOCK_WAIT``...).

        Returns:
            The finished process; its output is what the installer said.
        """
        text = INSTALLER.read_text(encoding="utf-8")
        assert text.rstrip().endswith('main "$@"')
        source = self.root / "install-functions.sh"
        source.write_text(text.rstrip()[: -len('main "$@"')])
        script = f'. {source}\nWORK={self.root}/work\nmkdir -p "$WORK"\n{driver}\n'
        environment = {"PATH": str(self.bin), "HOME": str(self.root), **(env or {})}
        shell = shutil.which("sh")
        assert shell is not None
        return subprocess.run(
            [shell, "-c", script],
            capture_output=True,
            text=True,
            timeout=60,
            env=environment,
            check=False,
            cwd=self.root,
        )


def new_shell(root: Path) -> Shell:
    """A directory of programs under ``root``, with nothing in it but the plain tools."""
    os.makedirs(root, exist_ok=True)
    return Shell(root)


#: What a server needs described before a function that says its lines can run (the platform, the
#: addresses, the ports): the part of ``main`` that comes before the steps.
DESCRIBED_SERVER = r"""
DRY_RUN=0
SKIP_SETUP=1
have_systemd() { return 0; }
setup_initialised() { return 0; }
INSTALL_METHOD=package
OS_ID=debian OS_VERSION=12 ARCH_NAME=amd64 STATUS=supported
KIND_80=free KIND_443=free HOLDERS_80="" HOLDERS_443=""
SERVER_ADDRESS=203.0.113.7 ADDRESS_FROM=declared
ADDRESS_PLACEHOLDER="<address>"
CONSOLE_URL="http://localhost:8080/login?with=token"
CONSOLE_TUNNEL="ssh -N -L 8080:127.0.0.1:8080 root@203.0.113.7"
"""


def dry_run(
    tmp_path: Path, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """The installer in its dry-run mode on a described Ubuntu 24.04, as a program."""
    release = tmp_path / "os-release"
    release.write_text('ID=ubuntu\nVERSION_ID="24.04"\nPRETTY_NAME="Ubuntu 24.04 LTS"\n')
    return subprocess.run(
        ["sh", str(INSTALLER), "--dry-run", *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={
            "PATH": os.environ["PATH"],
            "NOUST_OS_RELEASE": str(release),
            "NOUST_ARCH": "x86_64",
            "NOUST_MEMORY_MB": "4096",
            "NOUST_CPUS": "2",
            "NOUST_DISK_FREE_MB": "51200",
            "NOUST_PORT_HOLDERS": "",
            "NOUST_SERVER_ADDRESS": "203.0.113.7",
            **(env or {}),
        },
    )


def apt_calls(shell: Shell) -> list[str]:
    """The ``apt-get`` calls the installer made, as ``apt-get arguments``."""
    return [call for call in shell.calls() if call.startswith("apt-get")]
