# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Every WebSocket's permission: a handshake is a route like any other.

The streams are held to the permission of the HTTP route that reads the same
thing (a job's log, an application's journal, the event feed), checked with
:func:`noust.web.permissions.enforce.check_permission` in the security
middleware, the one place every handshake passes - so the second-factor and
usage-notice gates apply to a stream exactly as to a call, and a WebSocket
route missing from this map is refused rather than served.

A central's relay of a node's stream (``/ws/nodes/{node}/...``) needs
``fleet.read`` and what the node's own stream needs, the way the HTTP proxy
needs what the node's own path does.

Each stream also says what it is about (:data:`STREAM_SCOPING`), in the words of
:mod:`noust.web.permissions.scopes`: what is held in a team opens a team's streams
and never the server's, here and through a central.
"""

from __future__ import annotations

import re

from noust.core.paths import is_own_unit_name
from noust.core.utils import domain_to_app_name
from noust.web.permissions import Permission
from noust.web.permissions.scopes import INSTANCE, RESOURCE, SCOPED

#: The node relay's template, as FastAPI reports it without the converter.
NODE_STREAM_TEMPLATE = "/ws/nodes/{node}/{path}"
_NODE_STREAM_PATH = re.compile(r"^/ws/nodes/[^/]+(/.*)$")

#: Template to permission, for this server's own streams.
WEBSOCKETS: dict[str, str] = {
    # The console's live feed, like GET /events.
    "/ws/events": Permission.APPS_READ,
    # Every job's progress, like GET /api/jobs.
    "/ws/jobs": Permission.APPS_READ,
    # One job's log, like GET /api/jobs/{job_id}/log.
    "/ws/jobs/{job_id}": Permission.APPS_READ,
    # An application's journal, like GET /api/apps/{domain}/logs. The
    # console's own journal is refused below admin by the handler as well.
    "/ws/logs/{domain}": Permission.APPS_READ,
    # A container's log, followed live, like GET /api/docker/containers/{ref}/logs. The
    # handler holds it to the machine: a person of a team is told the container is not there.
    "/ws/docker/logs/{ref}": Permission.DOCKER_READ,
    # A terminal in an application (the server's is judged again by the handler, which
    # asks for what a root shell needs). Opened with a ticket the HTTP route minted.
    "/ws/terminal": Permission.APPS_TERMINAL,
    NODE_STREAM_TEMPLATE: Permission.FLEET_READ,
}

#: Template to what the stream is about, as :data:`noust.web.permissions.scopes.RULES` says it of a
#: route: the server (``instance``), a resource it names, or a list its handler narrows (``scoped``).
STREAM_SCOPING: dict[str, str] = {
    # The journal of Noust's own units.
    "/ws/events": INSTANCE,
    "/ws/jobs": SCOPED,
    "/ws/jobs/{job_id}": RESOURCE,
    # An application. A unit by its name is the server's: the handler says so.
    "/ws/logs/{domain}": RESOURCE,
    "/ws/docker/logs/{ref}": INSTANCE,
    # Judged by what its ticket names.
    "/ws/terminal": SCOPED,
    NODE_STREAM_TEMPLATE: RESOURCE,
}

#: The stream that follows a journal, whose last segment names an application or a unit.
LOGS_STREAM_TEMPLATE = "/ws/logs/{domain}"

#: What a node's stream this server does not know needs: the 3.0 rule for an
#: unknown path, anything that is not a read is ``admin``.
UNKNOWN_NODE_STREAM = Permission.APPS_MANAGE

_PARAMETER = re.compile(r"\{[^/{}]+\}")


def _compiled() -> list[tuple[re.Pattern[str], str, str]]:
    """
    Returns:
        Each of this server's own stream templates as a pattern, with its
        permission and the template, literal templates first.
    """
    entries = []
    for template, permission in WEBSOCKETS.items():
        if template == NODE_STREAM_TEMPLATE:
            continue
        parts = _PARAMETER.split(template)
        pattern = re.compile("^" + "[^/]+".join(re.escape(part) for part in parts) + "$")
        entries.append((len(parts), pattern, permission, template))
    entries.sort(key=lambda entry: entry[0])
    return [(pattern, permission, template) for _count, pattern, permission, template in entries]


def websocket_permission_for_template(template: str) -> str | None:
    """
    Args:
        template: A WebSocket route's template, such as ``/ws/jobs/{job_id}``.

    Returns:
        Its permission, or None when no entry names it.
    """
    return WEBSOCKETS.get(template)


def websocket_permissions(path: str) -> list[str] | None:
    """
    Everything a handshake to a concrete path needs.

    Args:
        path: The handshake's path, such as ``/ws/logs/shop.example.com``.

    Returns:
        The permissions, all of which the principal must hold; None for a
        path no entry covers, which the caller refuses.
    """
    relayed = _NODE_STREAM_PATH.fullmatch(path)
    if relayed is not None:
        inner = "/ws" + relayed.group(1)
        return [Permission.FLEET_READ, _own_permission(inner) or UNKNOWN_NODE_STREAM]
    own = _own_permission(path)
    return [own] if own is not None else None


def node_stream_permission(inner: str) -> str | None:
    """
    Args:
        inner: A stream of a server, from ``/ws`` on, such as ``/ws/events``.

    Returns:
        The permission it needs, or None for one this central does not know:
        a team is held only to what the central can name.
    """
    return _own_permission(inner)


def names_a_noust_unit(name: str) -> bool:
    """
    Whether what a journal's stream names is one of Noust's own units, as it is or as a domain becomes one.

    Such a journal is the server's whatever the store holds: an application whose domain spells the
    name of one of those units does not make it its own.

    Args:
        name: An application's domain, or a unit's name.

    Returns:
        True when it is.
    """
    unit = name.strip().lower().removesuffix(".service")
    return is_own_unit_name(unit) or is_own_unit_name(domain_to_app_name(unit))


def stream_template(inner: str) -> str | None:
    """
    Args:
        inner: A server's own stream, from ``/ws`` on.

    Returns:
        Its template, a key of :data:`STREAM_SCOPING`, or None for one this server does not know.
    """
    for pattern, _permission, template in _compiled():
        if pattern.fullmatch(inner):
            return template
    return None


def _own_permission(path: str) -> str | None:
    """
    Args:
        path: A path of one of this server's own streams.

    Returns:
        Its permission, or None.
    """
    for pattern, permission, _template in _compiled():
        if pattern.fullmatch(path):
            return permission
    return None
