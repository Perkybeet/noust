# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The list of the console's packages this Noust installs into its own copy: versions and hashes.

The copy runs as root, so what goes into it is not "the newest PyPI has today": it is a closed list
of versions, each with the SHA-256 of every wheel of it that a supported Python on a supported
processor can install, written by ``scripts/generate_web_stack_lock.py`` and carried inside the
package. The package is signed (OBS) or attested (PyPI), so the list inherits that signature, and pip
is run with ``--require-hashes --only-binary :all:``: a file whose hash is not in the list is refused,
and nothing is built from source, so no code of a package runs while it is installed.

One file per Python (``python3.11.txt``): a package can need another one only on an older Python
(``exceptiongroup`` below 3.11), so each Python's closure is resolved for that Python. A machine the
lists were not made for is refused before pip runs, with a sentence that says which.
"""

from __future__ import annotations

import hashlib
import json
import platform
import re
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

#: Where the lists travel: a directory of the package, declared in ``pyproject.toml``'s
#: package-data and in ``MANIFEST.in``.
LOCK_DIR = Path(__file__).with_name("web_stack_locks")

#: The Pythons a list is made for. The copy is made on Ubuntu 22.04 (3.10), Debian 12 and openSUSE
#: Leap 15.6 (3.11); the others cost a file each and cover a system whose own packages are removed.
PYTHONS: tuple[str, ...] = ("3.10", "3.11", "3.12", "3.13", "3.14", "3.15")

#: The processors a list covers, as ``uname -m`` says them (the two of ``platforms.py``).
MACHINES: tuple[str, ...] = ("x86_64", "aarch64")

#: Other spellings of the same processors.
_MACHINE_SPELLINGS = {"amd64": "x86_64", "arm64": "aarch64"}

#: The line of a list that says what it was made from.
INPUTS_PREFIX = "# inputs: "

#: One requirement of a list: a name pinned with ``==`` to one version.
_PIN = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([0-9][0-9A-Za-z.+!_-]*)")

#: One hash of a list.
_HASH = re.compile(r"--hash=sha256:([0-9a-f]{64})")


@dataclass(frozen=True)
class WebLock:
    """
    One list, as read from the package.

    Attributes:
        path: The file, which pip is given as it is.
        digest: The SHA-256 of the file: what the copy's marker records, so a copy is known to be
            this list's and not one made before it (or without one).
        pins: Each distribution's version, by its canonical name.
        hashes: Each distribution's accepted SHA-256 digests, by its canonical name.
        inputs: What the list says it was made from (:func:`inputs_digest`).
    """

    path: Path
    digest: str
    pins: Mapping[str, str]
    hashes: Mapping[str, tuple[str, ...]]
    inputs: str


def canonical(name: str) -> str:
    """The form of a distribution's name that two spellings of it share (PEP 503)."""
    return re.sub(r"[-_.]+", "-", name).lower()


def machine() -> str:
    """
    Name this processor the way the lists do.

    Returns:
        ``x86_64`` or ``aarch64`` for the ones the lists cover; anything else as ``uname -m``
        says it, lower-cased.
    """
    text = platform.machine().strip().lower()
    return _MACHINE_SPELLINGS.get(text, text)


def python_version() -> str:
    """This interpreter as the lists name it: ``3.11``."""
    return f"{sys.version_info.major}.{sys.version_info.minor}"


def lock_path(version: str | None = None) -> Path:
    """
    Say where the list of a Python is.

    Args:
        version: ``3.11``; this interpreter's when None.

    Returns:
        ``<LOCK_DIR>/python3.11.txt``, whether or not it exists.
    """
    return LOCK_DIR / f"python{version or python_version()}.txt"


def inputs_digest(specifiers: Iterable[str]) -> str:
    """
    Fingerprint what a list is made from, so that a list made from other inputs is told apart.

    Args:
        specifiers: What the console's table asks pip for (``fastapi>=0.109.0,<1``, ...).

    Returns:
        The SHA-256 of the specifiers and :data:`MACHINES`, as hexadecimal.
    """
    document = json.dumps(
        {"requirements": list(specifiers), "machines": list(MACHINES)}, sort_keys=True
    )
    return hashlib.sha256(document.encode("utf-8")).hexdigest()


def parse(text: str) -> tuple[dict[str, str], dict[str, tuple[str, ...]], str]:
    """
    Read a list.

    Args:
        text: The file.

    Returns:
        The pins and the hashes by canonical name, and the fingerprint of its inputs (empty when it
        does not say). A line that is neither a comment, a pin nor a hash is not read as either: the
        test that holds the lists rejects it, and pip is the one that reads the file for real.
    """
    pins: dict[str, str] = {}
    hashes: dict[str, list[str]] = {}
    inputs = ""
    current: str | None = None
    for raw in text.splitlines():
        line = raw.strip().rstrip("\\").strip()
        if line.startswith(INPUTS_PREFIX):
            inputs = line[len(INPUTS_PREFIX) :].strip()
            continue
        if not line or line.startswith("#"):
            continue
        pin = _PIN.fullmatch(line.split()[0]) if line.split() else None
        if pin is not None:
            current = canonical(pin.group(1))
            pins[current] = pin.group(2)
            hashes.setdefault(current, [])
            line = line[len(line.split()[0]) :].strip()
        for found in _HASH.finditer(line):
            if current is not None:
                hashes[current].append(found.group(1))
    return pins, {name: tuple(values) for name, values in hashes.items()}, inputs


def read(version: str | None = None) -> WebLock | None:
    """
    Read the list of a Python, as the package carries it.

    Args:
        version: ``3.11``; this interpreter's when None.

    Returns:
        The list, or None when the package has none for that Python.
    """
    path = lock_path(version)
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    pins, hashes, inputs = parse(data.decode("utf-8"))
    return WebLock(path, hashlib.sha256(data).hexdigest(), pins, hashes, inputs)


def covers_this_machine() -> bool:
    """Whether the lists were made for this processor."""
    return machine() in MACHINES
