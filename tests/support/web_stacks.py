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

import pytest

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
        looked_in = list(sys.path) if search is None else list(search)
        site = str(web_stack.environment_root() / web_stack.python_tag())
        if search is not None and all(entry == site for entry in looked_in):
            return real(looked_in)
        merged: dict[str, str | None] = dict(state["versions"])
        if site in looked_in:
            # What an import would find: the copy first, the system's for what it lacks.
            merged.update({k: v for k, v in real([str(site)]).items() if v is not None})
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
