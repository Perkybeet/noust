# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Whether Noust's own copy of the console's packages is behind, and how that is known.

The copy is made once and nobody renewed it. A package is **behind** when PyPI has a release that

1. the table admits (the floor and the ceiling of ``pyproject.toml``'s ``web`` extra, which is
   what ``noust web install`` hands to pip),
2. this Python can install (its ``requires-python``), final and not yanked,
3. is newer than the copy's,
4. was published after the copy was last found to be what pip resolves (made, or renewed
   without anything to change), and
5. is at least :data:`GRACE_DAYS` days old.

Age alone says nothing: a server is not behind because a year passed, but because something it
could have had matured. Point 4 keeps a package that another one's ceiling holds back (Starlette
under FastAPI) from being reported behind forever, since no renewal could change it. Point 5 is
a grace so that a release found broken the day after is not recommended. What it does **not** do
is read security advisories: that would mean sending the versions installed to a service or
reading a whole database, and the answer is said with this limit.

What is asked, and when: the index of each of the table's public packages on PyPI (the name of
the package is all the path says), once a day, only where the console runs on the copy, and
through the update check, so that ``updates.check`` turns it off (:meth:`UpdateChecker.refresh_web_stack
<noust.core.update_checker.UpdateChecker.refresh_web_stack>`). The answers are kept as the releases
PyPI has, not as a verdict, in the user's cache; ``noust health``, ``noust setup doctor`` and the
console only read it (:func:`behind`) and ask nothing.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from noust.core import package_index, paths, web_stack
from noust.core.fs import get_fs

log = logging.getLogger(__name__)

#: Days a release must have been out before the copy is said to be behind it.
GRACE_DAYS = 30

#: A completed round of questions is not repeated for a day.
CHECK_EVERY = 24 * 3600.0

#: A round that failed or was cut short is tried again after an hour, not on every command.
RETRY_AFTER = 3600.0

#: Seconds one index may take: the largest (cryptography) is a few megabytes, and this runs in
#: the background, never in front of a command.
FETCH_TIMEOUT = 25.0

#: Releases kept per project: the newest. The verdict is read from them, not stored.
KEEP_RELEASES = 40

CACHE_NAME = "web_stack_freshness.json"

_DAY = 86400.0

_FINAL = re.compile(r"\d+(?:\.\d+)*")
_CLAUSE = re.compile(r"(~=|==|!=|<=|>=|<|>)\s*(\d+(?:\.\d+)*)(\.\*)?")
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")


@dataclass(frozen=True)
class Release:
    """
    One release of a package, as PyPI lists it.

    Attributes:
        version: ``0.124.1``: only final releases are kept.
        uploaded: When its first file was uploaded, as seconds since the epoch.
        requires_python: Which Pythons can install it, as PyPI writes it (``>=3.9``).
    """

    version: str
    uploaded: float
    requires_python: str | None


@dataclass(frozen=True)
class Newer:
    """
    A package for which the copy is behind.

    Attributes:
        distribution: The package.
        installed: What the copy has.
        available: The newest release that meets the criterion.
        published: When that release was uploaded, as seconds since the epoch.
    """

    distribution: str
    installed: str
    available: str
    published: float

    def describe(self) -> str:
        """
        Say it in one phrase.

        Returns:
            ``fastapi 0.115.11 -> 0.124.1 (published 2026-10-24)``.
        """
        day = time.strftime("%Y-%m-%d", time.gmtime(self.published))
        return f"{self.distribution} {self.installed} -> {self.available} (published {day})"


def cache_file() -> Path:
    """Return where the releases PyPI listed are kept (the version check's directory)."""
    return paths.user_cache_dir() / CACHE_NAME


def _key(version: tuple[int, ...]) -> tuple[int, ...]:
    """Pad a version so that ``0.109`` and ``0.109.0`` compare equal."""
    return (*version, *([0] * (6 - len(version))))


def _bounds(
    requirement: web_stack.WebRequirement,
) -> tuple[tuple[int, ...], tuple[int, ...] | None]:
    """
    Read the floor and the ceiling of what pip is given for a package.

    Args:
        requirement: A row of the table.

    Returns:
        The floor, and the ceiling (exclusive) when the specifier has one.
    """
    floor = re.search(r">=\s*(\d+(?:\.\d+)*)", requirement.pip)
    ceiling = re.search(r"<\s*(\d+(?:\.\d+)*)", requirement.pip)
    return (
        _key(web_stack.parse_version(floor.group(1))) if floor else _key(()),
        _key(web_stack.parse_version(ceiling.group(1))) if ceiling else None,
    )


def _holds(operator: str, wanted: tuple[int, ...], wildcard: bool, python: tuple[int, ...]) -> bool:
    """Judge one clause of a ``requires-python`` the way PEP 440 reads it."""
    have, want = _key(python), _key(wanted)
    if operator in ("==", "!="):
        same = have[: len(wanted)] == wanted if wildcard else have == want
        return same if operator == "==" else not same
    if wildcard:
        return False
    if operator == "~=":
        return have >= want and have[: max(len(wanted) - 1, 1)] == wanted[: max(len(wanted) - 1, 1)]
    return {
        ">=": have >= want,
        "<=": have <= want,
        ">": have > want,
        "<": have < want,
    }[operator]


def python_admits(spec: str | None, python: tuple[int, ...]) -> bool:
    """
    Say whether a release's ``requires-python`` admits an interpreter.

    Args:
        spec: What PyPI says (``>=3.9,!=3.9.0``); None or empty admits every Python.
        python: The interpreter, ``(3, 12, 1)``.

    Returns:
        True when every clause holds. A specifier this cannot read is not admitted: a warning
        that cannot be acted on is worse than one that is not given.
    """
    if spec is None or not spec.strip():
        return True
    for raw in spec.split(","):
        found = _CLAUSE.fullmatch(raw.strip())
        if found is None:
            return False
        operator, number, wildcard = found.groups()
        wanted = tuple(int(part) for part in number.split("."))
        if not _holds(operator, wanted, bool(wildcard), python):
            return False
    return True


def _epoch(text: object) -> float | None:
    """Read the time PyPI gives a file (``2026-10-24T15:04:10.371825Z``), in UTC."""
    if not isinstance(text, str) or _TIME.match(text) is None:
        return None
    moment = datetime.strptime(text[:19], "%Y-%m-%dT%H:%M:%S")
    return moment.replace(tzinfo=timezone.utc).timestamp()


def _version_of(filename: str, distribution: str) -> str | None:
    """
    Read the version out of the name of a wheel or a source archive of a package.

    Args:
        filename: ``fastapi-0.120.0-py3-none-any.whl`` or ``fastapi-0.120.0.tar.gz``.
        distribution: The package it must belong to.

    Returns:
        The version, or None when the file is not of this package.
    """
    if filename.endswith(".whl"):
        parts = filename[: -len(".whl")].split("-")
        name, version = (parts[0], parts[1]) if len(parts) >= 5 else ("", "")
    else:
        stem = next(
            (
                filename[: -len(ext)]
                for ext in (".tar.gz", ".zip", ".tar.bz2")
                if filename.endswith(ext)
            ),
            "",
        )
        name, _, version = stem.rpartition("-")
    if re.sub(r"[-_.]+", "-", name).lower() != distribution:
        return None
    return version or None


def releases_from_index(document: Any, requirement: web_stack.WebRequirement) -> list[Release]:
    """
    Pick, out of a project's index, the releases the table admits.

    Args:
        document: What :func:`~noust.core.package_index.pypi_project` read; anything else
            than an index gives nothing.
        requirement: The package, whose specifier says which releases are admitted.

    Returns:
        The final, not yanked releases between the floor and the ceiling, oldest first, the
        newest :data:`KEEP_RELEASES` of them; each dated by its first file.
    """
    files = document.get("files") if isinstance(document, dict) else None
    if not isinstance(files, list):
        return []
    floor, ceiling = _bounds(requirement)
    found: dict[str, Release] = {}
    for entry in files:
        if not isinstance(entry, dict) or entry.get("yanked"):
            continue
        filename = entry.get("filename")
        uploaded = _epoch(entry.get("upload-time"))
        if not isinstance(filename, str) or uploaded is None:
            continue
        version = _version_of(filename, requirement.distribution)
        if version is None or _FINAL.fullmatch(version) is None:
            continue
        key = _key(web_stack.parse_version(version))
        if key < floor or (ceiling is not None and key >= ceiling):
            continue
        spec = entry.get("requires-python")
        known = found.get(version)
        if known is None or uploaded < known.uploaded:
            found[version] = Release(version, uploaded, spec if isinstance(spec, str) else None)
    ordered = sorted(found.values(), key=lambda r: _key(web_stack.parse_version(r.version)))
    return ordered[-KEEP_RELEASES:]


def newer_than_installed(
    installed: dict[str, str | None],
    offers: dict[str, list[Release]],
    stamp: float,
    now: float,
    python: tuple[int, ...],
) -> list[Newer]:
    """
    Apply the criterion: which packages of the copy are behind.

    Args:
        installed: The copy's versions by distribution.
        offers: The releases PyPI lists, by distribution.
        stamp: When the copy was last found to be what pip resolves, as seconds since the epoch.
        now: The time to judge at.
        python: The interpreter, ``(3, 12, 1)``.

    Returns:
        One entry per package that is behind, in the table's order, each with the newest
        release that meets every point of the criterion.
    """
    behind: list[Newer] = []
    for requirement in web_stack.REQUIREMENTS:
        have = installed.get(requirement.distribution)
        if not have:
            continue
        have_key = _key(web_stack.parse_version(have))
        best: Release | None = None
        for candidate in offers.get(requirement.distribution, ()):
            key = _key(web_stack.parse_version(candidate.version))
            if (
                key > have_key
                and candidate.uploaded > stamp
                and now - candidate.uploaded >= GRACE_DAYS * _DAY
                and python_admits(candidate.requires_python, python)
                and (best is None or key > _key(web_stack.parse_version(best.version)))
            ):
                best = candidate
        if best is not None:
            behind.append(Newer(requirement.distribution, have, best.version, best.uploaded))
    return behind


def _read_state() -> dict[str, Any]:
    """
    Read the file the answers are kept in.

    Returns:
        The document, with ``projects`` always a dict; what is missing, not JSON or not of this
        shape is an empty one.
    """
    loaded: Any = None
    try:
        loaded = json.loads(cache_file().read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.debug("Could not read %s: %s", cache_file(), exc)
    state: dict[str, Any] = loaded if isinstance(loaded, dict) else {}
    if not isinstance(state.get("projects"), dict):
        state["projects"] = {}
    return state


def _write_state(state: dict[str, Any]) -> None:
    """
    Write the answers through the filesystem seam, which replaces the file in one step (a
    console and a command may meet, and neither may read half a document).

    Args:
        state: The document.
    """
    target = cache_file()
    fs = get_fs()
    try:
        fs.make_dir(target.parent)
        fs.write_text(target, json.dumps(state))
    except OSError as exc:
        log.debug("Could not write %s: %s", target, exc)


def _offers(state: dict[str, Any]) -> dict[str, list[Release]]:
    """Read the releases kept, leaving out what does not have the shape of one."""
    offers: dict[str, list[Release]] = {}
    for name, items in state["projects"].items():
        if not isinstance(items, list):
            continue
        kept = []
        for item in items:
            if (
                isinstance(item, dict)
                and isinstance(item.get("version"), str)
                and isinstance(item.get("uploaded"), int | float)
            ):
                spec = item.get("requires_python")
                kept.append(
                    Release(
                        item["version"],
                        float(item["uploaded"]),
                        spec if isinstance(spec, str) else None,
                    )
                )
        offers[name] = kept
    return offers


def _runs_on_the_copy() -> bool:
    """Say whether the console runs on Noust's own copy: only then is its age worth saying."""
    return web_stack.environment_state().ready and not web_stack.distribution_verdict().valid


def _due(state: dict[str, Any], moment: float) -> bool:
    """Say whether a round of questions is owed."""
    checked, attempted = state.get("checked_at"), state.get("attempted_at")
    if isinstance(checked, int | float) and 0 <= moment - checked < CHECK_EVERY:
        return False
    return not (isinstance(attempted, int | float) and 0 <= moment - attempted < RETRY_AFTER)


def refresh(*, now: float | None = None) -> bool:
    """
    Ask PyPI which releases the console's packages have, when a day has passed.

    Silent whatever happens: a server with no route out, a project that does not answer or a
    cache that cannot be written leave the answers as they were and try again in an hour. The
    caller has already checked that the operator has not turned the update check off.

    Args:
        now: The time, for a test; the clock by default.

    Returns:
        True when a whole round of questions was answered; False when none was due or owed to
        this server, or the network cut it short (what it did learn is kept).
    """
    moment = time.time() if now is None else now
    state = _read_state()
    if not _due(state, moment) or not _runs_on_the_copy():
        return False
    state["attempted_at"] = moment
    complete = True
    for requirement in web_stack.REQUIREMENTS:
        try:
            document = package_index.pypi_project(requirement.distribution, timeout=FETCH_TIMEOUT)
        except package_index.FETCH_ERRORS as exc:
            log.debug("Could not read the releases of %s: %s", requirement.distribution, exc)
            complete = False
            break
        state["projects"][requirement.distribution] = [
            {"version": r.version, "uploaded": r.uploaded, "requires_python": r.requires_python}
            for r in releases_from_index(document, requirement)
        ]
    if complete:
        state["checked_at"] = moment
    _write_state(state)
    return complete


def _stamp() -> float | None:
    """Read when the live copy was last found to be what pip resolves."""
    return _epoch(web_stack.copy_stamp())


def behind(*, now: float | None = None) -> tuple[Newer, ...]:
    """
    Say which packages of the copy are behind, from what was last learned and no more.

    Asks nothing: ``noust health``, the doctor and the console read this on a request.

    Args:
        now: The time to judge at, for a test; the clock by default.

    Returns:
        What is behind, in the table's order; empty when the console does not run on the copy,
        when the copy does not say when it was made, or when nothing was learned.
    """
    state = _read_state()
    stamp = _stamp()
    site = web_stack.environment_site()
    if stamp is None or site is None or not state["projects"] or not _runs_on_the_copy():
        return ()
    import sys

    return tuple(
        newer_than_installed(
            web_stack.installed_versions([str(site)]),
            _offers(state),
            stamp,
            time.time() if now is None else now,
            tuple(sys.version_info[:3]),
        )
    )
