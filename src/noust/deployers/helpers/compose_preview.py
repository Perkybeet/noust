# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A Compose stack made safe to run beside the one it is a preview of.

A preview of a Compose application is the same repository checked out in a
directory of its own, and Compose derives the project from that directory, so
the containers, the default network and the named volumes are already apart
from the original's. What a compose file can still say that two copies cannot
both have is this module's business, and it is written to a file of its own
(``<stem>.noust-preview.yml``, beside the original) rather than edited in
place, because the original is repository content that the next update
replaces:

- **A project name** (``name:``): two copies of one name are one project.
- **Fixed container names**: the second copy fails to start.
- **Published ports**: only the web root service is published, on the loopback
  port the preview was given; every other published port would collide with
  the original's or with another preview's. The services still reach each other
  over the stack's network.
- **Host paths mounted into containers**: ``/srv/shop/uploads:/data`` is the
  original's data. It is redirected under the preview's own directory, so a
  pull request cannot write into production's files. A bind of an existing
  file (a certificate, a configuration) is read-only input, not data, and is
  left alone, mounted read-only once the paths are resolved. A path made of
  variables (``${DATADIR}:/data``) leads where the preview's own variables,
  copied from its original's, say: the mounts are taken from what Compose
  resolves the file to (:func:`isolate_resolved`), with the preview's ``.env``
  written, and a preview Compose cannot resolve does not run. Until Compose
  resolves it, such a path is a folder of the preview's own.
- **A file that includes or extends another file** is refused: what the other
  file brings is not in the document this module makes the preview's own.
- **Volumes and networks that exist outside the project** (``external: true``
  or a fixed ``name:``): made the project's own, which is an empty volume
  instead of production's.
- **An image tag**, when the service is built: ``image:`` beside ``build:``
  names what the build produces, and two projects building the same name would
  move one another's tag. The preview's image is named by Compose after its
  project.

What it cannot isolate it refuses: a stack on the host's network
(``network_mode: host``) takes the host's ports whatever is published, so two
copies cannot run, and a stack that publishes no web port has nothing to look
at. The host privilege guard still runs on the file this one is made from.
"""

from __future__ import annotations

import copy
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from noust.core.exceptions import DeploymentError
from noust.core.server_text import say
from noust.deployers.helpers.compose_ports import parse_ports, web_root_service

if TYPE_CHECKING:
    from noust.deployers.docker_compose import DockerComposeDeployer

#: The suffix of the file this module writes, before ``.yml``.
DERIVED_SUFFIX = ".noust-preview.yml"

#: The comment that names the file a derived one was made from.
MARKER = "# noust-preview-of:"

#: Where a preview's redirected host paths live, under its own directory.
DATA_DIR = ".noust-preview-data"

#: ``$VAR`` or ``${VAR}`` in a path Compose resolves later.
_VARIABLE = re.compile(r"\$")

#: What a mount source made of variables keeps in the name of the folder that stands for it.
_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(frozen=True)
class IsolatedStack:
    """
    A compose document made safe to run beside its original.

    Attributes:
        document: The new document.
        service: The web root service, the one the preview's site proxies to.
        port: The loopback port it is published on.
        container_port: The port inside the service's container.
        changes: What was changed, one line each, for the deployment's log.
        warnings: What could not be isolated and was left as it was.
    """

    document: dict[str, Any]
    service: str
    port: int
    container_port: int
    changes: tuple[str, ...]
    warnings: tuple[str, ...]


def derived_name(original: str) -> str:
    """
    Name the file a preview's compose file is written to.

    Args:
        original: The original's path relative to the application, in POSIX form.

    Returns:
        The same directory and stem with :data:`DERIVED_SUFFIX`.
    """
    path = Path(original)
    return str(path.with_name(path.stem + DERIVED_SUFFIX))


def is_derived(name: str) -> bool:
    """
    Tell whether a compose file name is one this module writes.

    Args:
        name: A path or a file name.

    Returns:
        True for a name ending in :data:`DERIVED_SUFFIX`.
    """
    return name.endswith(DERIVED_SUFFIX)


def original_of(text: str) -> str | None:
    """
    Read which file a derived one was made from.

    Args:
        text: The derived file's content.

    Returns:
        The original's path relative to the application, or None for a file
        that does not carry the marker (not one of ours).
    """
    for line in text.splitlines()[:5]:
        if line.startswith(MARKER):
            return line[len(MARKER) :].strip() or None
    return None


def render(isolated: IsolatedStack, *, domain: str, original: str) -> str:
    """
    Write an isolated document as the file Compose will read.

    Args:
        isolated: The result of :func:`isolate`.
        domain: The preview's domain, for the header.
        original: The original's path relative to the application.

    Returns:
        YAML text starting with a header and the marker that names the original.
    """
    header = (
        f"# Generated by Noust for the preview {domain}. Do not edit: it is written again at "
        "every update.\n"
        f"{MARKER} {original}\n"
    )
    body: str = yaml.safe_dump(isolated.document, sort_keys=False, default_flow_style=False)
    return header + body


def isolate(
    document: Any,
    *,
    port: int,
    app_path: Path,
    compose_dir: Path,
    is_file: Callable[[str], bool] = os.path.isfile,
    model: Mapping[str, Any] | None = None,
) -> IsolatedStack:
    """
    Make a compose document safe to run beside the stack it is a preview of.

    Args:
        document: The parsed compose file.
        port: The loopback port the web root service is published on.
        app_path: The preview's directory.
        compose_dir: The directory the compose file is in, which relative paths
            in it are relative to.
        is_file: Tells whether a host path is an existing regular file, which a
            bind mount leaves alone. Replaced in tests.
        model: What Compose resolves the file to with the preview's variables. Given, a service's
            mounts are taken from it, every path already resolved, instead of from the file.

    Returns:
        The new document and what was done to it.

    Raises:
        DeploymentError: The stack uses the host's network or publishes no web
            port, so two copies cannot run or there is nothing to open.
    """
    # Imported here: the deployer imports this module, and this reads its services the way it does.
    from noust.deployers.docker_compose import parse_services
    from noust.deployers.helpers.compose_guard import uses_composition

    if not isinstance(document, dict) or not isinstance(document.get("services"), dict):
        raise DeploymentError("No services defined in compose file")
    if uses_composition(document):
        # What another file brings (its services, ports, names and mounts) is not in this document,
        # so it cannot be made the preview's own.
        raise DeploymentError.from_text(say("compose_guard.preview_composed"))
    result: dict[str, Any] = copy.deepcopy(document)
    changes: list[str] = []
    warnings: list[str] = []
    services: dict[str, Any] = result["services"]

    for name, data in services.items():
        if isinstance(data, dict) and str(data.get("network_mode", "")) == "host":
            raise DeploymentError(
                f"{name} uses the host's network, so two copies of the stack cannot run",
                details="A service with network_mode: host listens on the host's own ports "
                "whatever is published; the preview would fight the original for them. Give "
                "the service the stack's network, or deploy this stack without previews.",
            )

    root = web_root_service(parse_services(result))
    if root is None:
        raise DeploymentError(
            "This stack publishes no web port, so a preview would have nothing to open",
            details="Previews proxy a service that publishes a TCP port at a number the compose "
            "file names (such as '3000:3000'). Publish one, or deploy this stack without previews.",
        )
    root_data = services[root]
    mapping = next(
        entry
        for entry in parse_ports(root_data.get("ports"))
        if entry.protocol == "tcp" and entry.host_port is not None
    )

    if result.pop("name", None) is not None:
        changes.append("dropped the project name: the preview's directory names its project")

    data_dir = app_path / DATA_DIR
    for name, data in services.items():
        if not isinstance(data, dict):
            continue
        if data.pop("container_name", None) is not None:
            changes.append(f"{name}: dropped its fixed container name")
        if name == root:
            data["ports"] = [f"127.0.0.1:{port}:{mapping.container_port}"]
            changes.append(
                f"{name}: published on 127.0.0.1:{port} (container port {mapping.container_port})"
            )
        elif data.pop("ports", None) is not None:
            changes.append(f"{name}: no longer published on the host")
        if "build" in data and data.pop("image", None) is not None:
            changes.append(f"{name}: the image tag is the project's own")
        resolved = _resolved_volumes(model, name)
        volumes = resolved if resolved is not None else data.get("volumes")
        if isinstance(volumes, list):
            place = _Place(app_path, compose_dir, data_dir, is_file, resolved is not None)
            data["volumes"] = [_volume(entry, name, place, changes, warnings) for entry in volumes]

    for section in ("volumes", "networks"):
        declared = result.get(section)
        if not isinstance(declared, dict):
            continue
        for item, spec in declared.items():
            if not isinstance(spec, dict):
                continue
            external = spec.pop("external", None)
            named = spec.pop("name", None)
            if external or named is not None:
                changes.append(
                    f"{section[:-1]} {item}: the project's own, not one that already exists"
                )
    return IsolatedStack(
        document=result,
        service=root,
        port=port,
        container_port=mapping.container_port,
        changes=tuple(changes),
        warnings=tuple(warnings),
    )


def _resolved_volumes(model: Mapping[str, Any] | None, service: str) -> list[Any] | None:
    """
    Read a service's mounts from the model Compose resolved, every path already a path.

    Args:
        model: The model; None when the file alone is isolated.
        service: The service.

    Returns:
        Its mounts, in the long form Compose prints; None when the model says nothing of the service.
    """
    if model is None:
        return None
    services = model.get("services")
    data = services.get(service) if isinstance(services, Mapping) else None
    volumes = data.get("volumes") if isinstance(data, Mapping) else None
    return copy.deepcopy(volumes) if isinstance(volumes, list) else None


@dataclass(frozen=True)
class _Place:
    """
    Where a preview's mounts are judged from.

    Attributes:
        app_path: The preview's directory.
        compose_dir: What relative sources are relative to.
        data_dir: Where redirected sources go.
        is_file: Tells whether a host path is a regular file.
        resolved: The mounts come from the model Compose resolved: no variable is left in them.
    """

    app_path: Path
    compose_dir: Path
    data_dir: Path
    is_file: Callable[[str], bool]
    resolved: bool


def _volume(
    entry: Any,
    service: str,
    place: _Place,
    changes: list[str],
    warnings: list[str],
) -> Any:
    """
    Redirect one mount of a service that would reach the original's files.

    Args:
        entry: The mount: ``source:target[:mode]`` or the long form.
        service: Its service, for the log.
        place: Where the preview is, and whether its mounts are resolved.
        changes: Receives what was redirected.
        warnings: Receives what could not be judged.

    Returns:
        The mount, redirected when its source is a host path outside the preview.
    """
    if isinstance(entry, dict):
        if entry.get("type", "bind") != "bind" or not isinstance(entry.get("source"), str):
            return entry
        redirected = _redirect(entry["source"], service, place, changes, warnings)
        if redirected is not None:
            return {**entry, "source": redirected}
        if place.resolved and _outside_file(entry["source"], place) and not entry.get("read_only"):
            # A file of the original's is read, never written, by a pull request.
            changes.append(f"{service}: {entry['source']} is mounted read-only")
            return {**entry, "read_only": True}
        return entry
    if not isinstance(entry, str):
        return entry
    source, sep, rest = entry.partition(":")
    if not sep:
        return entry  # an anonymous volume: the project's own
    redirected = _redirect(source, service, place, changes, warnings)
    return f"{redirected}:{rest}" if redirected is not None else entry


def _absolute(source: str, place: _Place) -> str:
    """
    Args:
        source: A mount's source that is a host path.
        place: Where the preview is.

    Returns:
        The path it names, normalised.
    """
    if source.startswith("~"):
        return os.path.normpath(os.path.expanduser(source))
    if source.startswith("/"):
        return os.path.normpath(source)
    return os.path.normpath(os.path.join(str(place.compose_dir), source))


def _inside(absolute: str, place: _Place) -> bool:
    """
    Args:
        absolute: A normalised host path.
        place: Where the preview is.

    Returns:
        True for the preview's own checkout or something in it.
    """
    inside = os.path.normpath(str(place.app_path))
    return absolute == inside or absolute.startswith(inside + os.sep)


def _outside_file(source: str, place: _Place) -> bool:
    """
    Args:
        source: A mount's source.
        place: Where the preview is.

    Returns:
        True for an existing file outside the preview's checkout.
    """
    if not source.startswith(("/", ".", "~")):
        return False
    absolute = _absolute(source, place)
    return not _inside(absolute, place) and place.is_file(absolute)


def _redirect(
    source: str,
    service: str,
    place: _Place,
    changes: list[str],
    warnings: list[str],
) -> str | None:
    """
    Decide where one mount's source goes.

    Args:
        source: The mount's source as written, or as Compose resolved it.
        service: Its service, for the log.
        place: Where the preview is, and whether its mounts are resolved.
        changes: Receives what was redirected.
        warnings: Receives what could not be judged.

    Returns:
        The new source, or None to leave it as written (a named volume, a path
        inside the preview, or a file).
    """
    if not source or not (source.startswith(("/", ".", "~", "$"))):
        return None  # a named volume: project-scoped by Compose
    if not place.resolved and _VARIABLE.search(source):
        # Where it leads is known once Compose resolves it with the preview's variables; until
        # then it is the preview's own, never what the original's variables name.
        target = os.path.join(str(place.data_dir), "unresolved", _UNSAFE.sub("_", source))
        warnings.append(
            f"{service}: the mount source {source} is made of a variable; until Compose resolves "
            f"it, it is the preview's own, under {DATA_DIR}"
        )
        return target
    absolute = _absolute(source, place)
    if _inside(absolute, place):
        return None  # the preview's own checkout
    if place.is_file(absolute):
        return None  # read-only input, not data
    target = os.path.join(str(place.data_dir), absolute.lstrip(os.sep))
    changes.append(f"{service}: {source} is the preview's own, under {DATA_DIR}")
    return target


def write_for(
    deployer: DockerComposeDeployer,
    original: Path,
    document: Any,
    *,
    model: Mapping[str, Any] | None = None,
) -> Path:
    """
    Write the copy of the compose file a preview runs, and return its path.

    The copy is made again at every deploy and update, from the original as the branch has it now, so
    a push that changes the compose file reaches the preview. It sits beside the original, because the
    paths in a compose file are relative to the file. A file by that name that is not ours, or a link,
    is the repository's and is never written over. Only paths of the model go into it, never the
    values of its variables, which are the stack's secrets.

    Args:
        deployer: The preview's deployer.
        original: The repository's compose file.
        document: The original, parsed.
        model: What Compose resolves the original to with the preview's variables (:func:`isolate`).

    Returns:
        The path of the copy.

    Raises:
        DeploymentError: The stack cannot run beside its original, no port was given to publish it on,
            or the name of the copy is taken.
    """
    if deployer.port is None:
        app = deployer.store.get_app(deployer.domain)
        deployer.port = app.port if app is not None else None
    if deployer.port is None:
        raise DeploymentError.from_text(say("compose_guard.preview_no_port"))
    isolated = isolate(
        document,
        port=deployer.port,
        app_path=deployer.app_path,
        compose_dir=original.parent,
        model=model,
    )
    relative = original.relative_to(deployer.app_path).as_posix()
    target = deployer.app_path / derived_name(relative)
    if target.is_symlink() or (
        target.exists()
        and original_of(target.read_text(encoding="utf-8", errors="replace")) is None
    ):
        raise DeploymentError.from_text(say("compose_guard.preview_copy_taken", name=target.name))
    deployer.fs.write_text(target, render(isolated, domain=deployer.domain, original=relative))
    deployer.logger.substep(f"Preview of {deployer.preview_parent}: running {target.name}")
    for change in isolated.changes:
        deployer.logger.substep(f"  {change}")
    for warning in isolated.warnings:
        deployer.logger.warning(f"Compose: {warning}")
    from noust.deployers.docker_compose import compose_file_in

    return compose_file_in(deployer.app_path, target.relative_to(deployer.app_path).as_posix())


def resolve_original(
    deployer: DockerComposeDeployer, original: Path
) -> tuple[dict[str, Any] | None, str]:
    """
    Ask Compose what the repository's compose file resolves to with the variables the preview has now.

    Args:
        deployer: The preview's deployer.
        original: The repository's compose file.

    Returns:
        The model and an empty sentence, or None and why there is none (:func:`resolve_model`).
    """
    from noust.deployers.helpers import compose_privileges
    from noust.deployers.helpers.compose_guard import resolve_model

    commands = []
    for argv in compose_privileges.resolve_commands(deployer):
        # They name the copy the preview runs, or no file yet: the original is asked instead.
        words = [word for at, word in enumerate(argv) if word != "-f" and argv[at - 1] != "-f"]
        commands.append([*words[:2], "-f", str(original), *words[2:]])
    return resolve_model(deployer.runner, commands, deployer.app_path)


def isolate_resolved(deployer: DockerComposeDeployer) -> Path:
    """
    Write a preview's copy again from what Compose resolves the original to, its ``.env`` written.

    Args:
        deployer: The preview's deployer, its compose file found.

    Returns:
        The path of the copy.

    Raises:
        DeploymentError: Compose cannot resolve the original with the preview's variables, so where
            its mounts lead cannot be told; or as :func:`write_for`.
    """
    original = deployer._find_compose_file()
    model, problem = resolve_original(deployer, original)
    if model is None:
        raise DeploymentError.from_text(
            say(
                "compose_guard.preview_unresolved",
                domain=deployer.domain,
                problem=problem,
                command=f"noust preview redeploy {deployer.domain}",
            )
        )
    return write_for(deployer, original, deployer._load_compose_document_at(original), model=model)
