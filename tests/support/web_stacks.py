# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The web packages of the releases a package install is made on, as their archives list them.

Read with ``apt-cache policy`` in each release's own image (December 2026). The console cannot
run on the first two: Debian 12's FastAPI 0.92 reads ``Annotated[..., Depends()]`` as a required
body, and Ubuntu 22.04's pydantic 1.8.2 cannot read ``X | None``.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from noust.core.runner import CommandResult, FakeRunner

DEBIAN_12 = {
    "fastapi": "0.92.0",
    "starlette": "0.26.1",
    "pydantic": "1.10.4",
    "uvicorn": "0.17.6",
    "psutil": "5.9.4",
    "httpx": "0.23.3",
    "websockets": "10.4",
    "cryptography": "38.0.4",
}

UBUNTU_22_04 = {
    "fastapi": "0.63.0",
    "starlette": "0.18.0",
    "pydantic": "1.8.2",
    "uvicorn": "0.15.0",
    "psutil": "5.9.0",
    "httpx": "0.22.0",
    "websockets": "9.1",
    "cryptography": "3.4.8",
}

UBUNTU_24_04 = {
    "fastapi": "0.101.0",
    "starlette": "0.31.1",
    "pydantic": "1.10.14",
    "uvicorn": "0.27.1",
    "psutil": "5.9.8",
    "httpx": "0.26.0",
    "websockets": "10.4",
    "cryptography": "41.0.7",
}

DEBIAN_13 = {
    "fastapi": "0.115.11",
    "starlette": "0.46.1",
    "pydantic": "2.10.6",
    "uvicorn": "0.32.0",
    "psutil": "7.0.0",
    "httpx": "0.28.1",
    "websockets": "15.0.1",
    "cryptography": "43.0.0",
}


def pretend_system(
    monkeypatch: pytest.MonkeyPatch, versions: Mapping[str, str | None]
) -> dict[str, dict[str, str | None]]:
    """
    Make this interpreter's own web packages the ones of a release.

    What is read from a directory a test names (Noust's own copy) is read for real; what is read
    from ``sys.path`` is ``versions``, with the copy's packages in front of them once it has been
    put in front, as an import would find them. ``sys.path`` is put back when the test ends.

    Args:
        monkeypatch: The test's patcher.
        versions: Each distribution's version; None for one that is not installed.

    Returns:
        A one-key dict whose ``versions`` the test may change to describe another system.
    """
    from noust.core import web_stack

    real = web_stack.installed_versions
    state: dict[str, dict[str, str | None]] = {"versions": dict(versions)}

    def fake(search: Sequence[str] | None = None) -> dict[str, str | None]:
        root = str(web_stack.environment_root())
        if search and all(str(entry).startswith(root) for entry in search):
            # A directory of the copy (the live one, a generation, the one being built): read it.
            return real(search)
        looked_in = list(sys.path) if search is None else list(search)
        merged: dict[str, str | None] = dict(state["versions"])
        live = web_stack.environment_site()
        if live is not None and str(live) in looked_in:
            # What an import would find: the copy first, the system's for what it lacks.
            merged.update({k: v for k, v in real([str(live)]).items() if v is not None})
        return merged

    monkeypatch.setattr(web_stack, "installed_versions", fake)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(web_stack, "_imported", lambda: [])
    return state


def make_ready_copy(root: Path, versions: Mapping[str, str] = DEBIAN_13) -> Path:
    """
    Write Noust's own copy of the console's packages as ``noust web install`` leaves it.

    Args:
        root: The directory of the copy.
        versions: What is installed in it.

    Returns:
        The directory for this interpreter's Python.
    """
    from noust.core import web_stack

    root.mkdir(mode=0o755, exist_ok=True)
    root.chmod(0o755)
    marker = root / web_stack.MARKER_NAME
    marker.write_text("{}\n", encoding="utf-8")
    marker.chmod(0o644)
    site = root / web_stack.python_tag()
    site.mkdir(parents=True, exist_ok=True)
    for name, version in versions.items():
        info = site / f"{name}-{version}.dist-info"
        info.mkdir(exist_ok=True)
        (info / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n", encoding="utf-8"
        )
    for path in (site, *site.iterdir()):
        path.chmod(0o755)
    return site


def write_dist_info(directory: Path, name: str, version: str) -> None:
    """
    Leave the metadata pip leaves beside a package, which is what a version is read from.

    Args:
        directory: The directory of packages.
        name: The distribution.
        version: Its version.
    """
    info = directory / f"{name}-{version}.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n", encoding="utf-8"
    )


def write_stack(directory: Path, versions: Mapping[str, str]) -> Path:
    """
    Write a directory of packages at the given versions.

    Args:
        directory: Where.
        versions: Each distribution's version.

    Returns:
        The directory.
    """
    directory.mkdir(parents=True, exist_ok=True)
    for name, version in versions.items():
        write_dist_info(directory, name, version)
    return directory


def use_lists(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """
    Give this test lists of the console's packages of its own, in place of the ones Noust carries.

    Args:
        monkeypatch: The test's patcher.
        tmp_path: Where the lists go.

    Returns:
        The directory of the lists.
    """
    from noust.core import web_stack_lock

    directory = tmp_path / "web-stack-lists"
    directory.mkdir(exist_ok=True)
    monkeypatch.setattr(web_stack_lock, "LOCK_DIR", directory)
    monkeypatch.setattr(web_stack_lock, "machine", lambda: "x86_64")
    return directory


#: Where the lists Noust carries are: a test writes its own and never there.
_PACKAGED_LISTS = Path(__file__).resolve().parents[2] / "src" / "noust" / "core" / "web_stack_locks"


def write_list(versions: Mapping[str, str]) -> Path:
    """
    Make ``versions`` the list of this Noust for this interpreter, as the generator writes one.

    Args:
        versions: Each distribution's version.

    Returns:
        The file.

    Raises:
        AssertionError: When the test has not called :func:`use_lists` (the packaged lists are
            never written by a test).
    """
    from noust.core import web_stack, web_stack_lock

    if web_stack_lock.LOCK_DIR.resolve() == _PACKAGED_LISTS:
        raise AssertionError("call use_lists() first: a test never writes the lists Noust carries")
    lines = [
        f"{web_stack_lock.INPUTS_PREFIX}"
        f"{web_stack_lock.inputs_digest(r.pip for r in web_stack.REQUIREMENTS)}"
    ]
    for name, version in sorted(versions.items()):
        lines.append(f"{web_stack_lock.canonical(name)}=={version} \\")
        lines.append(f"    --hash=sha256:{'0' * 64}")
    path = web_stack_lock.lock_path()
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


class PipRunner(FakeRunner):
    """
    A runner whose pip leaves what a real one would leave in the directory it is given.

    Made with ``versions``, it also makes them the list of this Noust (:func:`write_list`), which is
    what a real pip installs; ``listed=False`` leaves the list as it is, for a pip that leaves
    something else than the list.

    Attributes:
        versions: What the next pip installs.
        pip_exit_code: What pip answers.
        pip_stderr: What pip says when it fails.
        partial: Whether a failing pip leaves half of what it was installing behind.
        targets: The ``--target`` of every pip run.
        probe_exit_code: What the check that the whole console imports with the new copy answers.
        probe_stderr: What it says when it fails.
    """

    def __init__(
        self, versions: Mapping[str, str] = DEBIAN_13, *, exit_code: int = 0, listed: bool = True
    ) -> None:
        super().__init__()
        self.versions = dict(versions)
        if listed:
            write_list(self.versions)
        self.pip_exit_code = exit_code
        self.pip_stderr = ""
        self.partial = False
        self.targets: list[Path] = []
        self.probe_exit_code = 0
        self.probe_stderr = ""
        self.on_pip: Any = None

    def run(self, argv: Sequence[str], **kwargs: Any) -> CommandResult:  # type: ignore[override]
        if list(argv[1:4]) == ["-m", "pip", "install"]:
            target = Path(argv[argv.index("--target") + 1])
            self.targets.append(target)
            self.calls.append(tuple(argv))
            if self.on_pip is not None:
                self.on_pip(target)
            if self.pip_exit_code == 0:
                write_stack(target, self.versions)
                (target / "fastapi").mkdir(exist_ok=True)
                (target / "fastapi" / "__init__.py").write_text("", encoding="utf-8")
            elif self.partial:
                write_stack(target, dict(list(self.versions.items())[:3]))
            return CommandResult(
                argv=tuple(argv), exit_code=self.pip_exit_code, stderr=self.pip_stderr
            )
        if list(argv[1:3]) == ["-m", "noust.core.web_stack_probe"]:
            self.calls.append(tuple(argv))
            return CommandResult(
                argv=tuple(argv), exit_code=self.probe_exit_code, stderr=self.probe_stderr
            )
        return super().run(argv, **kwargs)


def serve_on_the_own_copy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """
    Make this a server whose console runs on Noust's own copy: the system's packages are those of
    Debian 12, and the copy is made by the real code over a pip that answers Debian 13's.

    Args:
        monkeypatch: The test's patcher.
        tmp_path: Where the copy goes.

    Returns:
        The directory of the copy.
    """
    from noust.core import paths, web_stack

    monkeypatch.setattr(paths, "WEB_ENV_DIR", tmp_path / "web-env")
    monkeypatch.setattr(web_stack, "_pip_available", lambda: True)
    monkeypatch.setattr(web_stack, "_PROC", tmp_path / "proc")
    monkeypatch.setattr(web_stack, "in_virtualenv", lambda: False)
    use_lists(monkeypatch, tmp_path)
    pretend_system(monkeypatch, DEBIAN_12)
    web_stack.build_environment(runner=PipRunner(DEBIAN_13))
    return tmp_path / "web-env"
