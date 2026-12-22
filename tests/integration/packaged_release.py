# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A harness container that installs and updates Noust as a server does: from an apt repository.

The other modes of ``run.py`` put a wheel in a virtual environment, which skips what an update of the
package is made of: the maintainer scripts, the files owned by dpkg, and the self-update, which runs
``apt-get install --only-upgrade noust``. Here the container has a repository of its own on its disk
(``/srv/noust-repo``), the released package goes in first and the one under test is published there
later, so the server finds it the way it finds a release.

The two packages come from the environment, because building one is a job of its own
(``packaging/obs/stage.sh`` and ``packaging/obs/build.sh`` inside an Ubuntu 24.04 container, from a
tree whose version ``scripts/release.py`` raised in a clone):

- ``NOUST_IT_OLD_DEB``: the released package, such as ``noust_4.3.0-1_all.deb``;
- ``NOUST_IT_NEW_DEB``: the package of this tree, with a higher version.
"""

from __future__ import annotations

import os
from pathlib import Path

import run

#: The container's own repository.
REPO = "/srv/noust-repo"

#: Writes the index of :data:`REPO` with dpkg alone (dpkg-dev is not on a server).
INDEX_SCRIPT = f"""set -e
cd {REPO}
: > Packages.new
for deb in *.deb; do
    dpkg-deb -f "$deb" >> Packages.new
    printf 'Filename: ./%s\\nSize: %s\\nSHA256: %s\\n\\n' "$deb" "$(stat -c %s "$deb")" \\
        "$(sha256sum "$deb" | cut -d' ' -f1)" >> Packages.new
done
mv Packages.new Packages
"""


def package_from(variable: str) -> Path:
    """
    Find one of the two packages.

    Args:
        variable: The environment variable that names it.

    Returns:
        The file.

    Raises:
        run.HarnessError: It is not set, or names no file.
    """
    value = os.environ.get(variable, "")
    path = Path(value).expanduser()
    if not value or not path.is_file():
        raise run.HarnessError(f"{variable} must name a noust .deb; it is {value!r}")
    return path


def publish(name: str, deb: Path) -> None:
    """
    Put a package in the container's repository, as a release reaches a distribution's.

    Args:
        name: The container.
        deb: The package, on the host.
    """
    print(f"[setup] publishing {deb.name} in {name}:{REPO}")
    run.docker_exec(name, f"mkdir -p {REPO}", timeout=15)
    run.sh(["docker", "cp", str(deb), f"{name}:{REPO}/{deb.name}"], timeout=60)
    run.docker_exec(
        name,
        f"chown -R root:root {REPO}; {INDEX_SCRIPT}"
        f"echo 'deb [trusted=yes] file:{REPO} ./' > /etc/apt/sources.list.d/noust.list",
        timeout=60,
    )


def install_released(name: str) -> str:
    """
    Install the released package, with what it recommends, as ``apt install noust`` does.

    Args:
        name: The container.

    Returns:
        The version it says it is.
    """
    publish(name, package_from("NOUST_IT_OLD_DEB"))
    print(f"[setup] apt install noust in {name}")
    run.docker_exec(
        name,
        "apt-get update -q >/dev/null && DEBIAN_FRONTEND=noninteractive apt-get install -y -q noust "
        "> /root/apt-install.log 2>&1 || { tail -40 /root/apt-install.log; exit 1; }",
        timeout=900,
    )
    version = run.docker_exec(name, "noust --version | head -1", timeout=60).stdout.strip()
    print(f"[setup] installed {version}")
    return version


__all__ = ["REPO", "install_released", "package_from", "publish"]
