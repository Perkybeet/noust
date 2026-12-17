# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What a stack is given from a folder that one of its own containers writes.

A path of a compose file is followed when the guard judges it and followed again by Docker each time a
container starts: at the deployment, at every restart and whenever the restart policy brings the container
back, which nothing of Noust is asked about. Between one and the other the path has to lead to the same
place. It does when only root can change the names on the way to it, and it does not when a container of the
stack writes one of the folders those names are in: a folder of the tree is then whatever that container left
there under its name, a link to any place of this server included.

So what Docker mounts and what it reads for a build has to be where no container of the stack writes
(:func:`judge`). A folder mounted whole is fine, since the names on the way to it are outside it, and so is
anything beside it. What is refused is a path **inside** a folder that a container has with write access,
whichever service mounts each: the same service with both is the same thing. A folder mounted read-only
(``:ro``) is not one a container writes.

Two kinds of container write: the ones the compose file describes (:attr:`Given.writes`) and the ones that
run now, made from the file that served before. The second are there while the new ones start, so what they
write counts until they are gone (``running`` of :func:`judge`).

A link found in a folder a container writes is judged by the same fact when the containers are read: it is
said as what it is (:func:`say_what_moved`), and never as something the stack was given by whoever deployed it.

What is compared is every name the kernel looks up on the way
(:func:`~noust.deployers.helpers.compose_paths.names_on_the_way`), not the text of the path: a link of the
repository that passes through a written folder, or a folder reached by two names, is the same thing.
"""

from __future__ import annotations

import posixpath
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from noust.core.server_text import say
from noust.deployers.helpers.compose_host import enabled
from noust.deployers.helpers.compose_paths import followed, names_on_the_way, within

if TYPE_CHECKING:
    from noust.core.docker.grants import Grants
    from noust.deployers.helpers.compose_guard import ComposeFindings, FindingKey

__all__ = [
    "KIND",
    "MOVED",
    "Given",
    "Writer",
    "given",
    "inside",
    "judge",
    "read_only",
    "running_writers",
    "say_what_moved",
    "through_a_written_link",
]

#: The kinds of finding this module makes (the second element of a finding's key): a path inside a folder a
#: container writes, and a mount of a container whose path has become a link in such a folder.
KIND, MOVED = "written", "moved"

#: The states of a container whose process cannot write anything: it is not there.
_NOT_RUNNING = frozenset({"created", "exited", "dead", "removing"})


@dataclass(frozen=True)
class Given:
    """
    A path of this server that Docker follows for a stack.

    Attributes:
        who: ``service web``, ``volume data``.
        source: The path as the file spells it.
        place: The path, absolute and cleaned.
        real: Where it leads now.
        names: Every name on the way to it, in the folder each really is in.
        writes: A container has it mounted and can write it.
    """

    who: str
    source: str
    place: str
    real: PurePosixPath
    names: tuple[PurePosixPath, ...]
    writes: bool


@dataclass(frozen=True)
class Writer:
    """
    A folder of this server that a container that runs now can write.

    Attributes:
        who: ``service web``.
        source: The folder as Docker recorded it.
        real: Where it leads now.
    """

    who: str
    source: str
    real: PurePosixPath


def read_only(volume: Any) -> bool:
    """
    Args:
        volume: One entry of ``volumes``, short (``src:dst[:mode]``) or long.

    Returns:
        Whether the container cannot write it. Anything that does not say so in the words Compose reads
        is writable, which is what Docker makes of it.
    """
    if isinstance(volume, Mapping):
        return enabled(volume.get("read_only"))
    parts = str(volume).split(":")
    return len(parts) > 2 and "ro" in [word.strip() for word in parts[-1].split(",")]


def given(who: str, source: str, joined: str, *, writes: bool) -> Given | None:
    """
    Read a path Docker follows for a stack.

    Args:
        who: ``service web``, ``volume data``.
        source: The path as the file spells it.
        joined: The same, absolute (relative paths joined to the directory they are read from).
        writes: A container has it mounted and can write it.

    Returns:
        It, or None for a path that cannot be followed, which the guard refuses for that.
    """
    place = posixpath.normpath(joined)
    real = followed(place)
    if real is None:
        return None
    names = dict.fromkeys((*names_on_the_way(place), *names_on_the_way(joined)))
    return Given(who, source, place, real, tuple(names), writes)


def inside(names: Iterable[PurePosixPath], folder: PurePosixPath) -> bool:
    """
    Args:
        names: The names on the way to a path.
        folder: A folder, where it really is.

    Returns:
        Whether one of them is in the folder: whoever writes the folder decides where the path leads.
    """
    return any(name != folder and within(name, folder) for name in names)


def running_writers(grants: Iterable[Grants]) -> tuple[Writer, ...]:
    """
    List the folders of this server that the containers of a stack can write now.

    Args:
        grants: What each container of the stack was given.

    Returns:
        The folders mounted with write access into a container that runs.
    """
    found: list[Writer] = []
    for one in grants:
        if one.state.lower() in _NOT_RUNNING:
            continue
        for bind in one.binds:
            real = None if bind.read_only else followed(bind.source)
            if real is not None:
                found.append(Writer(f"service {one.service or one.name}", bind.source, real))
    return tuple(found)


def judge(findings: ComposeFindings, running: Iterable[Writer] = ()) -> None:
    """
    Refuse each path that is inside a folder a container of the stack writes.

    Args:
        findings: What was found, which knows every path the stack is given
            (:attr:`~noust.deployers.helpers.compose_guard.ComposeFindings.given`); where the refusals go.
        running: What the containers that run now can write, besides what the file says.
    """
    now = tuple(running)
    refused = {
        (key[0], key[2])
        for sentence in findings.refused
        if (key := findings.keys.get(sentence)) is not None
    }
    for path in findings.given:
        key = (path.who, KIND, path.place)
        writer = next(
            (
                w
                for w in findings.given
                if w.writes
                and inside(path.names, w.real)
                # A path that leads out of the application to a folder it is itself in (``/``) is refused
                # for that: it is one thing, said once.
                and not (w == path and (path.who, path.place) in refused)
            ),
            None,
        )
        if writer is not None:
            findings.add(
                key,
                say(
                    "compose_guard.inside_written",
                    who=path.who,
                    source=path.source,
                    folder=writer.source,
                    writer=writer.who,
                ),
                refused=True,
            )
            continue
        left = next((w for w in now if inside(path.names, w.real)), None)
        if left is not None:
            findings.add(
                key,
                say(
                    "compose_guard.inside_written_now",
                    who=path.who,
                    source=path.source,
                    folder=left.source,
                    writer=left.who,
                ),
                refused=True,
            )


def through_a_written_link(findings: ComposeFindings) -> dict[str, FindingKey]:
    """
    Name the findings whose path leaves the application by a link that a container can have put there.

    Args:
        findings: What was found of a stack.

    Returns:
        The sentences, with their keys, of a path that goes through a link of a folder a container of the
        stack writes. Where such a link leads is not something whoever deployed the stack gave it.
    """
    folders = [path.real for path in findings.given if path.writes]
    return {
        sentence: key
        for sentence, links in findings.links.items()
        if (key := findings.keys.get(sentence)) is not None
        and any(inside(names_on_the_way(link), folder) for link in links for folder in folders)
    }


def say_what_moved(findings: ComposeFindings) -> None:
    """
    Say of a container's mount that its path is now a link of a folder a container of the stack writes.

    What the container has mounted is the place the link led to when it started, which is not the folder the
    stack names. The finding takes the place of the one that says the path is outside the application,
    which is of a kind a stack may be said to have had already.

    Args:
        findings: What the containers of a stack were given, as
            :func:`~noust.deployers.helpers.compose_running.facts_of` reads it.
    """
    for sentence, key in through_a_written_link(findings).items():
        findings.drop(sentence)
        findings.add(
            (key[0], MOVED, key[2]),
            say(
                "compose_guard.mount_moved",
                who=key[0],
                source=key[2],
                target=str(followed(key[2]) or key[2]),
            ),
            refused=True,
        )
