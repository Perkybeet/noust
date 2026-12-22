# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Whose each thing is that a compose file names, judged against what Noust registered.

A compose file can name what it did not make: the project it runs as (``name:``), a volume or a
network that already exists (``external``), a container's name (``container_name``) and the image
another application built (``image: <project>-<service>``). Any of them can be another
application's, or Noust's own, and Compose does not ask: with the same project name it recreates
the other stack's services and, with ``--remove-orphans``, removes the rest; with its volume it
reads the other stack's data.

The store is the authority (:meth:`noust.core.docker.owners.OwnerIndex.of_reference`), as it is
for every other Docker object. What belongs to another application or to Noust is refused with no
exception that can allow it (it is not this application's to take); what belongs to nobody (a
volume an operator made by hand) is something the stack is given from outside, refused for a new
stack and warned about for one that already had it, like everything else the guard weighs.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from noust.core.compose_yaml import load_compose
from noust.core.docker import names
from noust.core.docker.models import OwnerKind
from noust.core.docker.owners import OwnerIndex, registry_from_store
from noust.core.server_text import ServerText, say
from noust.core.teams.leftovers import name_seen
from noust.deployers.helpers.compose_host import enabled, items

if TYPE_CHECKING:
    from noust.core.store import NoustStore
    from noust.deployers.helpers.compose_guard import ComposeFindings, GuardContext


#: How what is Noust's own is said.
NOUST = "Noust"


@dataclass(frozen=True)
class Owners:
    """
    Whose Docker objects are, for one application.

    Attributes:
        index: What Noust registered, asked by name.
        domain: The application the file belongs to: what is its own is nobody else's finding.
        store: Says whether who asks sees an owner; None names every one.
    """

    index: OwnerIndex
    domain: str
    store: NoustStore | None = None

    @classmethod
    def of_store(cls, store: NoustStore, domain: str) -> Owners:
        """
        Args:
            store: The store, the instance's: the owner of an object is a fact, and who may see it
                is decided elsewhere.
            domain: The application.

        Returns:
            The owners as the store has them.
        """
        return cls(OwnerIndex(registry_from_store(store)), domain, store)

    def said(self, who: str, name: str, owner: str, sentence: ServerText) -> ServerText:
        """
        Say that something is another's, naming the other application only to who sees it.

        Args:
            who: What of the file uses it.
            name: The name as the file spells it.
            owner: Whose it is, as :meth:`other` answered.
            sentence: What is said to somebody who sees the owner.

        Returns:
            The sentence, or one that says no more than that the name is not available.
        """
        if self.store is None or owner == NOUST or name_seen(self.store, owner) is not None:
            return sentence
        return say("compose_guard.not_available", who=who, name=name)

    def mine(self, kind: str, name: str) -> bool:
        """
        Args:
            kind: ``project``, ``volume``, ``network``, ``container`` or ``image``.
            name: The name as the file spells it.

        Returns:
            Whether the name is this application's own: the volume its own project made.
        """
        owner = self.index.of_reference(kind, name)
        return owner.kind is OwnerKind.APP and owner.subject == self.domain

    def other(self, kind: str, name: str) -> str | None:
        """
        Args:
            kind: ``project``, ``volume``, ``network``, ``container`` or ``image``.
            name: The name as the file spells it.

        Returns:
            Whose it is when it is not this application's (the other application's domain, or
            Noust); None when it is this application's own or nobody's.
        """
        owner = self.index.of_reference(kind, name)
        if owner.kind is OwnerKind.NOBODY or (
            owner.kind is OwnerKind.APP and owner.subject == self.domain
        ):
            return None
        return owner.subject if owner.kind is OwnerKind.APP else NOUST


def own_project_names(document: Mapping[str, Any], env_project: str) -> list[str]:
    """
    List the project names a stack gives itself.

    Args:
        document: The compose file.
        env_project: ``COMPOSE_PROJECT_NAME`` as the project's ``.env`` sets it, empty for none.

    Returns:
        The names as Compose would take them, once each. A name made of variables is not one
        that can be read: ``-p`` takes the application's own and overrides it.
    """
    found: list[str] = []
    declared = document.get("name")
    for value in (declared if isinstance(declared, str) else "", env_project):
        if value.strip() and "$" not in value:
            name = names.project_of_directory(value.strip())
            if name not in found:
                found.append(name)
    return found


def declared_project(compose_path: Path) -> str | None:
    """
    Read the project a stack names itself: ``name:``, or ``COMPOSE_PROJECT_NAME`` in its ``.env``.

    Every command Noust runs passes ``-p``, so a stack that names its own project keeps the name it
    always had (renaming it would give it new, empty volumes) and no ``name:`` can claim another
    application's project without the guard seeing it.

    Args:
        compose_path: The compose file in use.

    Returns:
        The name as Compose would take it; None when the file names none, cannot be read, or
        names one made of variables (which only the model Compose resolves can read).
    """
    from noust.deployers.docker_compose import _env_project_name

    try:
        document = load_compose(compose_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return None
    found = own_project_names(
        document if isinstance(document, Mapping) else {}, _env_project_name(compose_path) or ""
    )
    return found[0] if found else None


def judge_project(
    findings: ComposeFindings, document: Mapping[str, Any], context: GuardContext
) -> None:
    """
    Judge the project a stack runs as: it is the application's, and nobody else's.

    Args:
        findings: Where the findings go.
        document: The compose file.
        context: What the guard knows of the application.
    """
    if not context.project:
        return
    own = own_project_names(document, context.env_project)
    for name in own:
        if name != context.project:
            findings.add(
                ("compose file", "project", name),
                say("compose_guard.project_names", name=name, project=context.project),
                refused=True,
            )
    if context.owners is None:
        return
    for name in dict.fromkeys([context.project, *own]):
        owner = context.owners.other("project", name)
        if owner is not None:
            findings.add(
                ("compose file", "project_taken", name),
                context.owners.said(
                    "compose.yaml",
                    name,
                    owner,
                    say("compose_guard.project_taken", name=name, owner=owner),
                ),
                refused=True,
                hard=True,
            )


def is_external(entry: Mapping[str, Any]) -> bool:
    """
    Args:
        entry: The definition of a volume or a network.

    Returns:
        Whether the stack does not make it (``external``, in either of its spellings).
    """
    external = entry.get("external")
    return enabled(external) or isinstance(external, Mapping)


def _external_name(key: str, entry: Mapping[str, Any]) -> str | None:
    """
    Args:
        key: The name a volume or a network has in the file.
        entry: Its definition.

    Returns:
        The name it has in Docker when the stack does not make it (``external``, in either of its
        spellings); None when the stack makes it.
    """
    external = entry.get("external")
    if not is_external(entry):
        return None
    legacy = external.get("name") if isinstance(external, Mapping) else None
    return str(entry.get("name") or legacy or key)


def judge_externals(
    findings: ComposeFindings, document: Mapping[str, Any], context: GuardContext
) -> None:
    """
    Judge the volumes and the networks the file does not make.

    Args:
        findings: Where the findings go.
        document: The compose file.
        context: What the guard knows of the application.
    """
    for section, kind in (("volumes", "volume"), ("networks", "network")):
        entries = document.get(section)
        if not isinstance(entries, Mapping):
            continue
        for key, entry in entries.items():
            if not isinstance(entry, Mapping):
                continue
            name = _external_name(str(key), entry)
            who = f"{kind} {key}"
            if name is None:
                # A volume or a network with a fixed ``name:`` that the stack makes is still the one
                # Docker has under that name when it exists: Compose uses it (and only says that its
                # labels are another project's), so a name of another application's is its data.
                declared = entry.get("name")
                fixed = declared if isinstance(declared, str) and "$" not in declared else ""
                owner = (
                    context.owners.other(kind, fixed)
                    if context.owners is not None and fixed
                    else None
                )
                if owner is not None and context.owners is not None:
                    taken = (
                        say("compose_guard.volume_taken", who=who, name=fixed, owner=owner)
                        if kind == "volume"
                        else say("compose_guard.network_taken", who=who, name=fixed, owner=owner)
                    )
                    taken = context.owners.said(who, fixed, owner, taken)
                    findings.add((who, f"{kind}_taken", fixed), taken, refused=True, hard=True)
                continue
            owner = context.owners.other(kind, name) if context.owners is not None else None
            if owner is not None and context.owners is not None:
                taken = (
                    say("compose_guard.volume_taken", who=who, name=name, owner=owner)
                    if kind == "volume"
                    else say("compose_guard.network_taken", who=who, name=name, owner=owner)
                )
                taken = context.owners.said(who, name, owner, taken)
                findings.add((who, f"{kind}_taken", name), taken, refused=True, hard=True)
            elif not (
                context.project
                and (name == context.project or name.startswith(f"{context.project}_"))
            ) and (context.owners is None or not context.owners.mine(kind, name)):
                outside = (
                    say("compose_guard.external_volume", who=who, name=name)
                    if kind == "volume"
                    else say("compose_guard.external_network", who=who, name=name)
                )
                findings.add((who, f"external_{kind}", name), outside, refused=True)


def judge_found(
    findings: ComposeFindings,
    document: Any,
    context: GuardContext,
    accepted: frozenset[tuple[str, str]] | None,
    look: Callable[[frozenset[str], str, frozenset[str]], tuple[frozenset[str], frozenset[str]]],
) -> frozenset[tuple[str, str]]:
    """
    Judge the fixed names of the volumes and networks the stack makes, against what is there already.

    Compose does not make one that exists: it uses it, whoever made it, exactly as if the file had said
    ``external``, so that is what it is judged as. A name that nothing has yet is the stack's to give, and
    one it was accepted with is its to go on with, which Docker is not asked about.

    Args:
        findings: Where the findings go.
        document: The model Compose resolves the file to, or the file when it resolves to none.
        context: What the guard knows of the application.
        accepted: The names the stack was accepted with, each as ``(volume or network, name)``. None for a
            stack from before they were written down: what its file names is only warned about.
        look: Given the projects the stack runs as, says which of some names of a ``volume`` or a
            ``network`` this server has, and which of those are not the stack's
            (:func:`~noust.deployers.helpers.compose_left.already_there`).

    Returns:
        The names the stack is accepted with once it passes. A volume nothing has yet is not one: when the
        stack makes it, Docker says that it did.
    """
    kept: set[tuple[str, str]] = set()
    if not isinstance(document, Mapping):
        return frozenset()
    # A stack from before every command named its project runs as the one its file says, which
    # :func:`judge_project` answers for.
    said = document.get("name")
    projects = frozenset({context.project, said if isinstance(said, str) else ""} - {""})
    for section, kind in (("volumes", "volume"), ("networks", "network")):
        entries = document.get(section)
        fixed = {
            f"{kind} {key}": entry["name"]
            for key, entry in (entries.items() if isinstance(entries, Mapping) else ())
            if isinstance(entry, Mapping)
            and not is_external(entry)
            and isinstance(entry.get("name"), str)
            and not entry["name"].startswith(tuple(f"{project}_" for project in projects))
        }
        new = frozenset(n for n in fixed.values() if accepted is None or (kind, n) not in accepted)
        there, others = look(projects, kind, new) if new else (new, new)
        kept.update(
            (kind, name)
            for name in fixed.values()
            if kind == "network" or name not in new or name in there
        )
        for who, name in fixed.items():
            if name not in others or (
                context.owners is not None and context.owners.other(kind, name) is not None
            ):
                continue
            found = (
                say("compose_guard.found_volume", who=who, name=name)
                if kind == "volume"
                else say("compose_guard.found_network", who=who, name=name)
            )
            findings.add((who, f"external_{kind}", name), found, refused=accepted is not None)
    return frozenset(kept)


def judge_service(
    findings: ComposeFindings, who: str, service: Mapping[str, Any], context: GuardContext
) -> None:
    """
    Judge the names a service claims: its container's and its image's.

    Args:
        findings: Where the findings go.
        who: ``service web`` or ``job migrate``.
        service: Its entry.
        context: What the guard knows of the application.
    """
    if context.owners is None:
        return
    container = service.get("container_name")
    if isinstance(container, str) and container and "$" not in container:
        owner = context.owners.other("container", container)
        if owner is not None:
            findings.add(
                (who, "container_taken", container),
                context.owners.said(
                    who,
                    container,
                    owner,
                    say("compose_guard.container_taken", who=who, name=container, owner=owner),
                ),
                refused=True,
                hard=True,
            )
    for image in _images_of(service):
        owner = context.owners.other("image", image)
        if owner is not None:
            findings.add(
                (who, "image_taken", image),
                context.owners.said(
                    who,
                    image,
                    owner,
                    say("compose_guard.image_taken", who=who, name=image, owner=owner),
                ),
                refused=True,
                hard=True,
            )


def _images_of(service: Mapping[str, Any]) -> list[str]:
    """
    Args:
        service: A service or job entry.

    Returns:
        The images it names that are not made of variables: the one it runs, the names its build
        tags the image with (which would replace another application's image under its own name), and
        the images it mounts the files of.
    """
    named: list[Any] = [service.get("image")]
    build = service.get("build")
    if isinstance(build, Mapping):
        named.extend(items(build.get("tags")))
    for mount in items(service.get("volumes")):
        if isinstance(mount, Mapping) and mount.get("type") == "image":
            named.append(mount.get("source"))
    return [name for name in named if isinstance(name, str) and name and "$" not in name]
