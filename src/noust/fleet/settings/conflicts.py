# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Where a setting of the fleet stays behind and applying it does not change that (item 230).

A server that does not hold the fleet's value is usually just behind, and an apply fixes it. Two
things an apply cannot fix, and the status must not call "not applied yet", because the screen
then promises a change that never comes:

- **The server holds one of the same name that this central did not make** (``held``). Nothing of
  this central is recorded for it, so an apply reports a conflict and leaves it as it is: only a
  person takes it over, and it can be told from the server alone, by asking what it holds with the
  one question an apply asks (:func:`noust.fleet.settings.push.find`).
- **The server refused the value** (``rejected``): it answered the last apply of this very value
  with a 4xx. The same value gets the same answer from the same Noust, so a server that has been
  updated since is only behind, and is tried again. It is told from the record of that apply, which
  the central keeps with its jobs, and a server that failed (a 5xx) or did not answer is not one
  that said no.

Neither is guessed. A server whose listing cannot be read is left as it is (behind), and what an
apply recorded for another value of the fleet says nothing about this one.

What a server holds is never carried further than the question: the conflict names the setting by
what it is called, never by what it contains (a webhook is a credential).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from noust.core.server_text import say
from noust.fleet.aggregate import (
    RESOURCES,
    Asker,
    NodeView,
    Part,
    Resource,
    gather,
)
from noust.fleet.settings.push import find, listing_paths

if TYPE_CHECKING:
    from noust.fleet.nodes import NodeManager

__all__ = [
    "HELD_VIEW",
    "REFUSED_STATUSES",
    "WHYS",
    "Conflict",
    "held",
    "refusal",
    "what_is_held",
]

#: The two ways a setting stays behind for good.
WHYS = ("held", "rejected")

#: What a server answers when it is the value it does not accept: the request was understood and
#: its content refused. Not 401, 403 (who is asking), 404 and 405 (a route it lacks), 429 or any 5xx
#: (it failed, and may not the next time).
REFUSED_STATUSES = frozenset({400, 409, 413, 422})


@dataclass(frozen=True)
class Conflict:
    """
    What a setting cannot be given by applying it, and why.

    Attributes:
        why: ``held`` or ``rejected`` (:data:`WHYS`).
        message: Noust's sentence, in English; the console says the coded one in its language.
        hint: What can be done about it.
        coded: The sentence as a catalog code with its values (``ServerText.to_dict``).
        said: For ``rejected``, what the server answered, as the apply recorded it (the
            credentials it was sent are taken out of it).
        code: For ``rejected``, the server's own error code.
        output: For ``rejected``, the server's answer, verbatim.
    """

    why: str
    message: str
    hint: str | None
    coded: dict[str, Any]
    said: str | None = None
    code: str | None = None
    output: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Returns: The conflict as the status carries it in a cell."""
        return {
            "why": self.why,
            "message": self.message,
            "hint": self.hint,
            "coded": self.coded,
            "said": self.said,
            "code": self.code,
            "output": self.output,
        }


def held(resource: str, name: str) -> Conflict:
    """
    Args:
        resource: The kind.
        name: The setting.

    Returns:
        The conflict of a server that holds one of that name the fleet did not make.
    """
    sentence = say("fleet_settings.item_conflict", kind=resource, name=name)
    return Conflict("held", sentence.text, sentence.hint, sentence.to_dict())


def refusal(
    resource: str,
    name: str,
    version: int | None,
    attempt: Mapping[str, Any] | None,
    *,
    noust: str | None = None,
) -> Conflict | None:
    """
    Say whether the last apply of this very value was refused by the server.

    Args:
        resource: The kind.
        name: The setting.
        version: The version of the fleet's value now.
        attempt: What the last apply recorded for this server and setting (the item of the job);
            None when none did.
        noust: The Noust the server runs now, as the registry has it.

    Returns:
        The conflict, or None when the server did not say no to this value: nothing was tried, it
        was tried at another value or on another Noust, it worked, or it failed some way that is
        not a refusal.
    """
    if attempt is None or version is None:
        return None
    if attempt.get("state") != "failed" or attempt.get("version") != version:
        return None
    if attempt.get("noust") != noust:
        return None
    if attempt.get("status") not in REFUSED_STATUSES:
        return None
    sentence = say("fleet_settings.item_refused", kind=resource, name=name)
    said = attempt.get("message")
    code = attempt.get("code")
    output = attempt.get("output")
    return Conflict(
        "rejected",
        sentence.text,
        sentence.hint,
        sentence.to_dict(),
        said=said if isinstance(said, str) else None,
        code=code if isinstance(code, str) else None,
        output=output if isinstance(output, str) else None,
    )


# ------------------------------------------------------------------ what a server holds


def _build(view: NodeView) -> list[dict[str, Any]]:
    """
    Args:
        view: One server.

    Returns:
        One row for each listing it answered: the path and its answer.
    """
    return [
        {"node": view.name, "path": part.path, "answer": view.parts[part.key]}
        for part in HELD_VIEW.parts
        if part.key in view.parts
    ]


#: What each server holds, as a fleet view: the listings an apply asks before it writes. Every
#: part is optional, because a listing a server does not give leaves that kind unknown and nothing
#: else; and it is asked only of the servers where something needs it (:func:`what_is_held`).
HELD_VIEW = Resource(
    "held_settings",
    tuple(
        Part(kind, path, required=False, title=f"What it holds ({kind})")
        for kind, path in listing_paths().items()
    ),
    ttl=10.0,
    max_stale=0.0,
    build=_build,
)


def _register() -> None:
    """Add the view to the aggregator's, once."""
    RESOURCES.setdefault(HELD_VIEW.name, HELD_VIEW)


class _Unread(Exception):
    """A listing that the server did not give."""


class _Listings:
    """What a server answered, as the thing :func:`~noust.fleet.settings.push.find` asks."""

    def __init__(self, answers: Mapping[str, Any]) -> None:
        self._answers = answers

    def call(
        self,
        method: str,
        path: str,
        *,
        body: Any = None,
        params: Mapping[str, Any] | None = None,
    ) -> Any:
        """
        Args:
            method: Always ``GET``: nothing is written.
            path: The listing.
            body: Unused.
            params: Unused.

        Returns:
            What the server answered for it.

        Raises:
            _Unread: The server gave no answer for it.
        """
        if method != "GET" or path not in self._answers:
            raise _Unread(path)
        return self._answers[path]


def what_is_held(
    wanted: Mapping[str, Collection[tuple[str, str]]],
    *,
    asker: Asker,
    manager: NodeManager,
    refresh: bool = True,
) -> dict[tuple[str, str, str], bool]:
    """
    Ask some servers whether they hold some settings, by the name the fleet gives them.

    Args:
        wanted: Each server, and the ``(kind, name)`` of the settings to ask it about.
        asker: Who asks.
        manager: The node registry.
        refresh: Ask even a server whose answer is a few seconds old.

    Returns:
        ``(server, kind, name)`` to whether the server holds one, for those it could be read for;
        what could not be read is not in it.

    Raises:
        SealError: This central is locked; no server can be reached.
    """
    if not wanted:
        return {}
    _register()
    result = gather(
        HELD_VIEW.name, asker=asker, manager=manager, nodes=sorted(wanted), refresh=refresh
    )
    answers: dict[str, dict[str, Any]] = {}
    for row in result.items:
        answers.setdefault(str(row["node"]), {})[str(row["path"])] = row["answer"]
    found: dict[tuple[str, str, str], bool] = {}
    for node, settings in wanted.items():
        listings = _Listings(answers.get(node, {}))
        for resource, name in settings:
            try:
                found[(node, resource, name)] = find(listings, resource, name) is not None
            except _Unread:
                continue
    return found
