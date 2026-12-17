# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Which of this machine's ports a site may be pointed at for somebody who does not run the machine.

The web server reaches the loopback, where databases, engines and Docker itself answer without asking
anything. Who runs the server points a site wherever it wants. Anybody else publishes what its own
applications answer on, and an application's word for that is not enough: the ports of a Compose stack
come from a file of its repository. What Noust gave it, or what the kernel and Docker say, is.

:func:`is_port_of` is the one question, asked by every door that takes a port for a site.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping

from noust.core.exceptions import PermissionError as NoustPermissionError
from noust.core.runner import CommandRunner, get_runner
from noust.core.server_text import ServerText, say
from noust.core.store import App, NoustStore, get_store
from noust.core.teams import current_scope
from noust.managers.port_claims import APP, STACK, PortClaims

#: The process that holds a port Docker publishes for a container.
_DOCKER_PROXY = "docker-proxy"

#: The type whose port is read from its repository. Noust chooses every other's.
_PORT_FROM_A_FILE = "docker-compose"


def _answered_by(port: int, apps: Mapping[str, App], runner: CommandRunner) -> bool | None:
    """
    Ask the kernel and Docker whether what answers on a port is one of some applications.

    Args:
        port: The port.
        apps: The applications, by domain.
        runner: Runs ``ss`` and ``docker``.

    Returns:
        True when everything on the port is theirs, on every address; False when anything is not or
        it cannot be told; None when nothing is there.
    """
    # Imported here: the deployers import the managers.
    from noust.deployers.bluegreen import listeners_on
    from noust.managers.service_manager import ServiceManager
    from noust.managers.site_topology import app_of_container, published_containers

    listeners = listeners_on(port, runner=runner)
    if listeners is None:
        return False
    containers = [container for at, container in published_containers(runner) or [] if at == port]
    if not listeners and not containers:
        return None
    if any(app_of_container(container, apps.values()) is None for container in containers):
        return False
    units = (
        {unit for app in apps.values() for unit in ServiceManager(runner=runner).app_units(app)}
        if listeners
        else set()
    )
    units = {name.removesuffix(".service") for name in units}
    return all(
        (bool(containers) and listener.process == _DOCKER_PROXY)
        or (listener.unit is not None and listener.unit.removesuffix(".service") in units)
        for listener in listeners
    )


def is_port_of(
    port: int,
    apps: Iterable[App],
    *,
    declared: Collection[int] = (),
    store: NoustStore | None = None,
    runner: CommandRunner | None = None,
) -> bool:
    """
    Whether a port is one that some applications answer on.

    Args:
        port: The port.
        apps: The applications.
        declared: The ports a stack publishes on this machine's loopback, for one that is being
            deployed: the store does not know its file yet.
        store: The store; the process-wide one by default.
        runner: Runs the readings; the process-wide one by default.

    Returns:
        True for a port Noust gave one of them, and for one that only they hold now. Never for one
        that is also the system's, a database's, an engine's or another application's.
    """
    own = {app.domain: app for app in apps}
    if not own:
        return False
    runner = runner or get_runner()
    target = store or get_store()
    claims = [
        claim
        for claim in PortClaims(runner=runner, store=target).claims(listening=False)
        if claim.port == port
    ]
    if any(claim.kind not in (APP, STACK) for claim in claims):
        return False
    if any(claim.owner not in own for claim in claims):
        # Two that say they have it, as a file of a repository may: whose it is now decides.
        return _answered_by(port, own, runner) is True
    given = [c for c in claims if c.kind == APP and own[c.owner].app_type != _PORT_FROM_A_FILE]
    # Its own port was free when Noust gave it one, and is where its site goes already. The ports
    # of its copies follow from that one.
    if any(not claim.detail for claim in given):
        return True
    answered = _answered_by(port, own, runner)
    if answered is None:
        return bool(given) or port in declared or any(claim.kind == STACK for claim in claims)
    return answered


def answered_by(
    port: int, apps: Iterable[App], *, runner: CommandRunner | None = None
) -> bool | None:
    """
    Whether what answers on a port now is one of some applications.

    Args:
        port: The port.
        apps: The applications.
        runner: Runs the readings; the process-wide one by default.

    Returns:
        True when it is, False when it is not or cannot be told, None when nothing answers.
    """
    return _answered_by(port, {app.domain: app for app in apps}, runner or get_runner())


def ports_given_to(app: App, *, prefixes: bool = True, store: NoustStore | None = None) -> set[int]:
    """
    List the ports an application was given: by Noust, or by whoever runs it.

    Each was asked about when it was set, so it stays the application's while nothing answers on it.

    Args:
        app: The application.
        prefixes: Include the ports the prefixes of its site are sent to.
        store: The store; the process-wide one by default.

    Returns:
        The port Noust chose for it and those of its units, and the ones its names and the prefixes of
        its site are sent to. Not the port of a Compose stack, which a file of its repository says.
    """
    from noust.managers.site_policy import SitePolicyManager

    target = store or get_store()
    given = {record.port for record in target.list_domains(app.domain)}
    if prefixes:
        given |= {route.port for route in SitePolicyManager(target).get(app.domain).routes}
    if app.app_type != _PORT_FROM_A_FILE:
        given.add(app.port)
        given |= {row.port for row in target.list_services() if app.id and row.app_id == app.id}
    return {port for port in given if port}


def require_port_of(
    port: int,
    apps: Iterable[App],
    permission: str,
    *,
    field: str,
    refusal: ServerText | None = None,
    store: NoustStore | None = None,
    runner: CommandRunner | None = None,
) -> None:
    """
    Refuse a port that is not those applications', unless the caller runs the server.

    Args:
        port: The port a site is to be pointed at.
        apps: The applications the caller may publish.
        permission: What pointing it at any port needs, held by the caller's role on the server.
        field: The request field the error names.
        refusal: What the error says, for a door that does not publish a site.
        store: The store; the process-wide one by default.
        runner: Runs the readings; the process-wide one by default.

    Raises:
        NoustPermissionError: 403 for any other port.
    """
    if current_scope().holds_on_server(permission):
        return
    if not is_port_of(port, apps, store=store, runner=runner):
        # Nothing of what does hold it: asking for a port is not a way to learn what runs here.
        raise NoustPermissionError.from_text(
            refusal or say("scope.port_not_here", port=port), field=field
        )
