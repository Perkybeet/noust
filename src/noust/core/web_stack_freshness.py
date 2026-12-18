# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Whether Noust's own copy of the console's packages is the list this Noust carries.

The copy is installed from a closed list of versions and hashes that travels inside the package
(:mod:`noust.core.web_stack_lock`), so "new enough" has one meaning: the copy is that list. It stops
being it when Noust is updated by the package manager alone (``apt upgrade`` brings a new list and
renews nothing), when a renewal was put back after the console did not start on it, or when the copy
was made by an earlier build that installed whatever PyPI resolved. Nothing here asks the network:
``noust health``, ``noust setup doctor`` and the console read the copy and the list, both on disk.
"""

from __future__ import annotations

from dataclasses import dataclass

from noust.core import web_stack, web_stack_lock
from noust.core.server_text import say


@dataclass(frozen=True)
class Newer:
    """
    One package whose version in the copy is not the one of the list.

    Attributes:
        distribution: The package, by its canonical name.
        installed: What the copy has; None when the list has it and the copy does not.
        listed: What the list says; None when the copy has a package the list does not.
    """

    distribution: str
    installed: str | None
    listed: str | None

    def describe(self) -> str:
        """
        Say it in one phrase.

        Returns:
            ``fastapi 0.115.11 -> 0.162.5``; a dash for a side that does not have it.
        """
        return f"{self.distribution} {self.installed or '-'} -> {self.listed or '-'}"


@dataclass(frozen=True)
class Behind:
    """
    How the copy differs from the list this Noust carries.

    Attributes:
        changes: The packages whose versions differ, those of the console's table first.
        unlisted: Whether the copy was installed without this list (by an earlier build, or from
            another release's list), which matters even where every version is the same: what was
            installed was not checked against these hashes.
    """

    changes: tuple[Newer, ...]
    unlisted: bool

    def describe(self) -> str:
        """
        Say it in one line.

        Returns:
            The packages that differ, joined by ``; ``; when none does, that it was installed
            without a list.
        """
        if self.changes:
            return "; ".join(item.describe() for item in self.changes)
        return say("web_stack.unlisted").text


def _runs_on_the_copy() -> bool:
    """Say whether the console runs on Noust's own copy: only then is it worth saying."""
    return web_stack.environment_state().ready and not web_stack.distribution_verdict().valid


def behind() -> Behind | None:
    """
    Say whether the live copy is not this Noust's list, and how.

    Asks nothing: ``noust health``, the doctor and the console read this on a request.

    Returns:
        How it differs; None when it is the list, when the console does not run on the copy, or
        when this Noust carries no list for this Python (``noust web install`` says that one).
    """
    if not _runs_on_the_copy():
        return None
    lock = web_stack_lock.read() if web_stack_lock.covers_this_machine() else None
    site = web_stack.environment_site()
    if lock is None or site is None:
        return None
    installed = web_stack.all_versions(site)
    changes = tuple(
        Newer(name, before, after)
        for name, before, after in web_stack.version_changes(installed, dict(lock.pins))
    )
    unlisted = web_stack.installed_from_lock() != lock.digest
    if not changes and not unlisted:
        return None
    return Behind(changes, unlisted)
