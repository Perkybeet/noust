# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Fetch Docker's command line, Compose's plugin and buildx's plugin for the central's image, each fixed by the sum
of its file.

The central deploys containers on its machine's Docker when it is asked to (docs/central-deploy-here.md),
and talks to it with the ``docker`` program, the ``docker compose`` plugin and the ``docker buildx`` plugin, so
the image carries the three. buildx is not an extra: ``docker build`` is BuildKit's and refuses to build without it
("BuildKit is enabled but the buildx component is missing", which is what a Dockerfile deployed from the central of
a NAS ended in), and the question of which digest a tag has now, asked of a registry without downloading the image
(``docker buildx imagetools inspect``), is buildx's too. They are downloaded here, in a build stage of their own that
the final image copies three files out of, and nothing of the build (no package manager, no download tool) reaches
the final image.

**Fixed by sum.** A file is written only after its SHA-256 is the one below: a release that is replaced
upstream, or a download that is altered on the way, fails the build instead of shipping. The sums of Compose and
of buildx are the ones their own releases publish (``checksums.txt`` of the release); Docker's are those of the
``.sha256`` file that download.docker.com keeps beside each static package (the earlier pins were taken from the
files as downloaded, when it kept none). Each was compared with a second download on 2026-12-16, and a rebuild
that finds another file stops.

**Why these versions.** Docker 29.10.2 (API 1.57), Compose 5.8.1 and buildx 0.39.1, the newest of each on
2026-12-16. The program is built to ask the engine which API it speaks and to use the lower of the two, so one
client has to serve the 20.10 of Debian 12 (API 1.41), the Docker of a Synology (24.0.2, API 1.43) and the 29.x of
a UGREEN. An engine from 29.0 to 29.2 refuses a client older than API 1.44, which rules out an old client, and the
newer client is the one that negotiates down: ``tests/integration/docker_run.py`` runs this very trio, in the
image, against the 20.10 engine (all eighteen scenarios) and against the 24.0.2 and 29.x ones (a stack edited and
put back when its new document did not start, a stack that already ran adopted with none of its containers
restarted, the client negotiating the API, the pre-flight of a central that deploys here), the same day.

**What is left open.** Trivy (0.70.0, the one security.yml runs, ``--ignore-unfixed``) reads the Go version and the
modules a binary was built with. The trio before this one (29.9.3, 5.7.1 and 0.39.0) had 22 advisories of high
severity: Go 1.26.10's standard library in the command line, Go 1.27.4's in both plugins, golang.org/x/net in
both, klauspost/compress in Compose and moby/go-archive in buildx. Docker 29.10.2 is built with Go 1.27.5 and has
none. Compose 5.8.1 (klauspost/compress 1.20.5) and buildx 0.39.1 are the newest releases there are, and still
carry 8 each: Go 1.27.4's standard library (five), golang.org/x/net 0.60.0 and 0.62.0 (two in buildx, three in
Compose) and, in buildx, moby/go-archive 0.2.0. Their fixes are in Go 1.26.12 or 1.27.5, golang.org/x/net 0.64.0 and
moby/go-archive 0.3.0, and neither project has published a release that builds with them: nothing here is put in
``.trivyignore``, and the next release of either that does is the one to pin (``test_central_image_docker_client``
holds the floor the three have reached). The central only talks to the engine's local socket and serves nothing to
a network, which does not close an advisory, only says how much it weighs while it stays open.

A Compose reads a service to another configuration hash than another version of it does, so a stack that a
Compose of another version started looks changed to it in every container; adopting such a stack is refused
saying which Compose made it (``compose_adopt.rehearse_up``) and nothing is recreated, which the harness holds
(scenario 11) as it holds that a stack the same Compose started is adopted without a restart. Neither is a claim
about an engine nobody ran: what each age of engine says to this trio is what the integration harness checks,
not this file.

It uses the standard library only, because the stage it runs in has Python and nothing else.
"""

from __future__ import annotations

import hashlib
import io
import platform
import stat
import sys
import tarfile
import urllib.request
from collections.abc import Callable
from pathlib import Path

DOCKER_VERSION = "29.10.2"
COMPOSE_VERSION = "5.8.1"
BUILDX_VERSION = "0.39.1"

#: What each architecture is called by Docker's static packages and by Compose's releases, the name buildx's
#: releases give it, and the SHA-256 of the file each ships:
#: ``machine -> (docker's name, docker's sum, compose's sum, buildx's sum)``.
PINS: dict[str, tuple[str, str, str, str]] = {
    "x86_64": (
        "x86_64",
        "6813af07af22b513006ef8c5a06ce9de8e19342274fdd300999ebd11ef5501d9",
        "cf2713394ca63900da5d00e0be12045634cea93a504e1ab2f2ae24eed7f2d359",
        "903090816da68f8bc1a2ff5346dd163a5adacfce4548d003c75df42cd47a9bf4",
    ),
    "aarch64": (
        "aarch64",
        "99b00c61e432feedd1c723fb95c9d8b639e7d46948d527346764f467611d205f",
        "e169103deb35aa6633a78eca0a2a0658275d573dd689a33c839c71badfa00cce",
        "05c88e0f9152825e609a1cdb391faf14d5f94d23d071eaecb87bae69d98da8b8",
    ),
}

#: What buildx's releases call each processor.
BUILDX_ARCH = {"x86_64": "amd64", "aarch64": "arm64"}

#: Where each file is downloaded from.
DOCKER_URL = "https://download.docker.com/linux/static/stable/{arch}/docker-{version}.tgz"
COMPOSE_URL = (
    "https://github.com/docker/compose/releases/download/v{version}/docker-compose-linux-{arch}"
)
BUILDX_URL = (
    "https://github.com/docker/buildx/releases/download/v{version}/buildx-v{version}.linux-{arch}"
)

#: The seconds a download may take to answer.
TIMEOUT = 300

Opener = Callable[[str], bytes]


class PinError(Exception):
    """A file is not the one that was pinned."""


def download(url: str) -> bytes:
    """
    Fetch a file.

    Args:
        url: An https address.

    Returns:
        Its bytes.
    """
    if not url.startswith("https://"):
        raise PinError(f"{url} is not an https address")
    with urllib.request.urlopen(url, timeout=TIMEOUT) as response:
        data: bytes = response.read()
    return data


def verified(data: bytes, wanted: str, name: str) -> bytes:
    """
    Check a file against the sum it was pinned to.

    Args:
        data: The file.
        wanted: Its SHA-256, in hex.
        name: What to call it in the error.

    Returns:
        The file, unchanged.

    Raises:
        PinError: When its sum is another, naming both.
    """
    found = hashlib.sha256(data).hexdigest()
    if found != wanted:
        raise PinError(f"{name} is not the file that was pinned: expected {wanted}, got {found}")
    return data


def install(
    destination: Path, machine: str | None = None, fetch: Opener | None = None
) -> list[Path]:
    """
    Put the two programs where the final image copies them from.

    Args:
        destination: An existing directory; it gets ``docker``, ``docker-compose`` and ``docker-buildx``.
        machine: The processor, as ``platform.machine()`` says it; this machine's by default.
        fetch: Gets a file from an address; :func:`download` by default, looked up when called.

    Returns:
        The three files written, executable.

    Raises:
        PinError: A processor that has no pin, or a file whose sum is not its pin: nothing of it is
            written.
    """
    get = fetch or download
    arch = machine or platform.machine()
    if arch not in PINS:
        raise PinError(f"there is no pinned Docker client for {arch}: {', '.join(PINS)}")
    name, docker_sum, compose_sum, buildx_sum = PINS[arch]
    package = verified(
        get(DOCKER_URL.format(arch=name, version=DOCKER_VERSION)),
        docker_sum,
        f"docker-{DOCKER_VERSION}.tgz",
    )
    compose = verified(
        get(COMPOSE_URL.format(arch=name, version=COMPOSE_VERSION)),
        compose_sum,
        f"docker-compose-linux-{name}",
    )
    buildx = verified(
        get(BUILDX_URL.format(arch=BUILDX_ARCH[arch], version=BUILDX_VERSION)),
        buildx_sum,
        f"buildx-v{BUILDX_VERSION}.linux-{BUILDX_ARCH[arch]}",
    )
    with tarfile.open(fileobj=io.BytesIO(package), mode="r:gz") as archive:
        member = archive.extractfile("docker/docker")
        if member is None:
            raise PinError(f"docker-{DOCKER_VERSION}.tgz has no docker/docker")
        program = member.read()
    written = []
    for file_name, content in (
        ("docker", program),
        ("docker-compose", compose),
        ("docker-buildx", buildx),
    ):
        path = destination / file_name
        path.write_bytes(content)
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        written.append(path)
    return written


def main(argv: list[str]) -> int:
    """
    Args:
        argv: The destination directory.

    Returns:
        0 when the three programs were written, 1 when a file was not the one pinned.
    """
    if len(argv) != 1:
        print("usage: install_docker_client.py DESTINATION", file=sys.stderr)  # noqa: T201
        return 2
    destination = Path(argv[0])
    destination.mkdir(parents=True, exist_ok=True)
    try:
        written = install(destination)
    except PinError as exc:
        print(f"install_docker_client: {exc}", file=sys.stderr)  # noqa: T201
        return 1
    for path in written:
        print(f"{path}: {hashlib.sha256(path.read_bytes()).hexdigest()}")  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
