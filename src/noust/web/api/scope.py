# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Holding every request to the teams of whoever makes it.

:func:`enforce_scope` is installed on the API router beside ``require_auth``,
so no route can forget it. It works out the principal's
:class:`~noust.core.teams.scope.Scope`, makes it the ambient one (so
:func:`noust.core.teams.scoped.scoped_store` asks the store with it from
anywhere below), and, for a principal whose role on the server does not hold what
the route needs, or that does not see every team, holds the route to what
:mod:`noust.web.permissions.scopes` says it is about:

- a **resource** route is answered 404 when its resource is not visible - the
  same answer as for one that does not exist, never 403 - and 403 when the
  principal sees it but does not hold the route's permission in its team;
- an **instance** route is refused (403 ``instance_scope_required``): what is
  held in a team is held over the team's resources and never over the server;
- **open** routes are held to the permissions of the principal's instance role,
  as before teams, and **scoped** ones are left to their handler, which asks
  the scoped store;
- a call **through the central to a server assigned to the principal's team**
  (``/api/nodes/{node}/api/...``) is held twice: the server must be the team's
  (404 otherwise), and the call it forwards is judged by this same table applied
  to the server's own path. A server from before :data:`INSTANCE_PERMISSIONS_SINCE`
  takes the central's token for an instance principal, so what a team member may
  not do on the central (anything about the machine) must be refused here,
  before it is forwarded.

A principal that sees every team and holds what the route needs by its role on the
server passes straight through: nothing here changes what the master token, a
central, an ``admin`` or a server nobody organised in teams does. **Seeing every
team is not enough by itself**: whoever belongs to all the teams there are (the
only one, often) sees everything, and still does in each what its role there
says, and to the server what its role on the server says.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping
from typing import Any

from fastapi import Depends, HTTPException, Request

from noust.core.exceptions import ValidationError
from noust.core.server_text import ServerText, say
from noust.core.store import NodeRecord
from noust.core.teams import (
    Scope,
    ScopedStore,
    Target,
    TeamStore,
    bind_for_request,
    current_scope,
)
from noust.core.versions import parse_version
from noust.managers.database.registry import DatabaseRegistry
from noust.web.auth import ensure_permission, require_auth
from noust.web.permissions import PUBLIC
from noust.web.permissions.enforce import (
    PermissionDenied,
    required_permissions,
    route_template,
)
from noust.web.permissions.principal import permissions_of, scope_of
from noust.web.permissions.registry import (
    NODE_PROXY_TEMPLATE,
    match_path,
    permission_for_route,
    proxied_path,
)
from noust.web.permissions.scopes import (
    APP,
    BODY,
    DATABASE,
    DEPLOYMENT,
    DOMAIN,
    INSTANCE,
    JOB,
    NODE,
    OPEN,
    PATH,
    QUERY,
    RESOURCE,
    SCOPED,
    SERVER_PARTS,
    TEAM,
    Ref,
    Rule,
    reaches_rows_of_no_team,
    rule_for,
)
from noust.web.permissions.team_roles import (
    instance_permissions_of,
    permissions_at,
    settle_at,
)
from noust.web.permissions.websockets import (
    STREAM_SCOPING,
    node_stream_permission,
    stream_template,
)

logger = logging.getLogger(__name__)

#: The first release whose API is told by its central what a person may do to the server as a whole
#: (``X-Noust-Actor-Instance-Permissions``). A central holds the calls a server from before it cannot
#: judge: see :func:`hold_to_node_version`.
INSTANCE_PERMISSIONS_SINCE = "4.4.0"

#: Where a resource of no team lives: what is held there is what the role on the server holds.
_NO_TEAM = Target(0, 0, 0)

#: What is said of a resource that is not there, or not there for the caller.
_NOT_FOUND: Mapping[str, str] = {
    APP: "Application not found: {value}",
    DOMAIN: "Not found: {value}",
    DATABASE: "Database not found: {value}",
    DEPLOYMENT: "Deployment not found: {value}",
    JOB: "Job not found: {value}",
    TEAM: "Team not found: {value}",
    NODE: "Node not found: {value}",
}


def not_found(kind: str, value: str) -> HTTPException:
    """
    The one answer for a resource a principal may not know exists.

    Args:
        kind: What was asked for (:data:`~noust.web.permissions.scopes.APP`...).
        value: What it was called.

    Returns:
        A 404, in the shape every other 404 of the API has.
    """
    return HTTPException(status_code=404, detail=_NOT_FOUND[kind].format(value=value))


async def _json_object(request: Request) -> dict[str, Any] | None:
    """
    Args:
        request: The request.

    Returns:
        Its JSON body when it is an object, otherwise None. The bytes are
        the ones the handler's own parser reads (Starlette keeps them on the
        request), so what is checked here is what the handler acts on.
    """
    try:
        raw = await request.body()
        value = json.loads(raw) if raw else None
    except (ValueError, UnicodeDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _values(ref: Ref, request: Request, body: dict[str, Any] | None) -> list[str]:
    """
    Read the parameters that name a resource.

    Args:
        ref: The reference.
        request: The request.
        body: Its JSON object body, when it has one.

    Returns:
        The values, in the order of ``ref.names``.

    Raises:
        ValidationError: When one is missing or is not a string, which the
            handler would refuse as well; refusing here keeps a body this
            module reads differently from the handler from being acted on.
    """
    values: list[str] = []
    for name in ref.names:
        if ref.where == PATH:
            raw: Any = request.path_params.get(name)
        elif ref.where == QUERY:
            raw = request.query_params.get(name)
        else:
            raw = body.get(name) if body is not None else None
        if not isinstance(raw, str) or not raw.strip():
            raise ValidationError(f"{name} is required", details=f"Give {name}.", field=name)
        values.append(raw.strip())
    return values


def _resolve(ref: Ref, values: list[str], scoped: ScopedStore) -> Target | None:
    """
    Find where a resource the principal sees lives.

    Args:
        ref: What kind of resource.
        values: Its name, from :func:`_values`.
        scoped: The scoped store of the principal.

    Returns:
        Its team, project and environment (0 where it has none), or None when
        the principal does not see the resource (or it does not exist: the two
        are one answer).
    """
    if ref.kind == APP:
        app = scoped.get_app(values[0].lower())
        return scoped.placement_of_project(app.project_id, app.environment_id) if app else None
    if ref.kind == DOMAIN:
        return scoped.placement_of_domain(values[0].lower())
    if ref.kind == DATABASE:
        engine, name = values
        # The route accepts an engine by any of its names (pg, mariadb...); the store has one.
        engine = DatabaseRegistry.canonical(engine) or engine.lower()
        record = scoped.get_database(name, engine)
        if record is None:
            return None
        return scoped.placement_of_project(record.project_id, record.environment_id)
    if ref.kind == DEPLOYMENT:
        deployment = scoped.get_deployment(int(values[0])) if values[0].isdigit() else None
        return scoped.placement_of_domain(deployment.domain) if deployment is not None else None
    if ref.kind == JOB:
        job = scoped.get_job(values[0])
        return scoped.placement_of_domain(job.domain) if job is not None else None
    if ref.kind == TEAM:
        from noust.core.teams import TeamStore

        team = TeamStore(scoped.store).get_team(values[0])
        if team is None or not scoped.scope.sees_team(team.id):
            return None
        return Target(team.id, 0, 0)
    if ref.kind == NODE:
        # A server nobody took is the instance's: a member is told it is not there.
        return scoped.placement_of_node(values[0])
    raise ValueError(f"Unknown resource kind {ref.kind!r}")  # a typo in the table


async def placements_of(
    request: Request, rule: Rule
) -> list[tuple[Ref, str | None, Target | None]]:
    """
    Say where each resource a route is addressed to lives, whoever the principal is.

    The reading :func:`enforce_scope` does for a principal that does not see every team, for the guards
    that ask about a resource after it (the approval policy's environment): the same references, read
    the same way, from the same ambient scope.

    Args:
        request: The request.
        rule: The route's rule (:func:`~noust.web.permissions.scopes.rule_for`).

    Returns:
        ``(reference, name, target)`` for each reference of the rule: the first name it is read from and
        where the resource is, or None for a target when it is not found, is not seen or is not named.
    """
    if rule.scoping != RESOURCE:
        return []
    body = await _json_object(request) if any(ref.where == BODY for ref in rule.refs) else None
    scoped = ScopedStore()
    found: list[tuple[Ref, str | None, Target | None]] = []
    for ref in rule.refs:
        try:
            values = _values(ref, request, body)
        except ValidationError:
            found.append((ref, None, None))
            continue
        found.append((ref, values[0], _resolve(ref, values, scoped)))
    return found


def _refuse_instance(permission: str, scope: Scope) -> PermissionDenied:
    """
    Args:
        permission: What the route needs.
        scope: Whose call it is.

    Returns:
        The refusal of something about the whole server to a principal whose role on the server does
        not hold it.
    """
    if scope.sees_all:
        return PermissionDenied.from_text(
            "instance_scope_required", permission, say("scope.server_role", permission=permission)
        )
    return PermissionDenied(
        "instance_scope_required",
        permission,
        "This is about the whole server, and your account belongs to some of its teams only",
        "Ask an administrator of this server, or work inside your team's applications.",
    )


def require_instance_scope(permission: str) -> None:
    """
    Refuse, inside a handler, a part of a route that is about the whole server.

    The route is named in :data:`~noust.web.permissions.scopes.SERVER_PARTS` with the same
    permission: a central reads there which calls a server from before
    :data:`INSTANCE_PERMISSIONS_SINCE` would not refuse by itself.

    For a route whose body can ask for something the server owns (a flag that
    installs a package as root, say) while the rest of it is a team's own: the
    route's rule cannot be "instance" for every call, so the handler says it for
    the one that is. Rule 4 still holds: it is the same refusal
    :func:`enforce_scope` gives an instance route, from the same scope.

    Args:
        permission: What that part needs, held by the caller's role on the server.

    Raises:
        PermissionDenied: 403 ``instance_scope_required`` when the caller does
            not see every team, or holds the permission in a team and not on the server.
    """
    scope = current_scope()
    if not scope.holds_on_server(permission):
        raise _refuse_instance(permission, scope)


def holds_instance_scope(permission: str) -> bool:
    """
    Ask what :func:`require_instance_scope` asks, where the answer changes what is done.

    Args:
        permission: What the server's part of the call needs.

    Returns:
        Whether the caller's role on the server holds it. The route is in
        :data:`~noust.web.permissions.scopes.SERVER_PARTS` all the same.
    """
    return current_scope().holds_on_server(permission)


async def _held_by_server_role(request: Request, session: Mapping[str, Any]) -> bool:
    """
    Whether the caller's role on the server holds everything a request needs.

    Args:
        request: The request, after routing.
        session: The authenticated payload.

    Returns:
        True when no team of the caller's is what allows the call: always for the master token, a
        central and an account whose teams add nothing to its role.
    """
    own = instance_permissions_of(session)
    if permissions_of(session) <= own:
        return True
    needed = await required_permissions(request)
    return needed is not None and frozenset(needed) - {PUBLIC} <= own


async def enforce_scope(request: Request, session: dict[str, Any] = Depends(require_auth)) -> None:
    """
    Bind the principal's scope to the request and hold the route to it.

    Args:
        request: The request.
        session: The authenticated payload; empty for a public route.

    Raises:
        HTTPException: 404 for a resource the principal does not see.
        PermissionDenied: 403 for a permission the principal lacks in the
            resource's team, or for a server-wide route it may not call.
        ValidationError: 400 for a parameter that names a resource and is
            missing.
    """
    if not session:
        return
    scope = scope_of(session)
    bind_for_request(scope)
    request.state.scope = scope
    if not session.get("fleet") and (
        scope.sees_all and permissions_of(session) <= instance_permissions_of(session)
    ):
        # No team adds anything to what this principal holds: there is no place to look for.
        return

    template = route_template(request)
    if template is None:
        return
    method = request.method.upper()
    permission = permission_for_route(method, template)
    if permission is None or permission == PUBLIC:
        return
    rule = rule_for(method, template)
    if session.get("fleet"):
        # A central's teams are its own business: what it says of the person is what they hold over
        # this server, which is what a route of the server's is about.
        if rule is not None and rule.scoping == INSTANCE:
            settle_at(session, scope.instance_permissions)
        elif rule is not None and rule.scoping == RESOURCE and scope.restricted:
            await _hold_rows_of_no_team(request, scope, rule)
        return
    by_role = scope.sees_all and await _held_by_server_role(request, session)
    if rule is None:
        if by_role:
            return
        logger.error("No scope rule for %s %s; refusing it to a team member", method, template)
        raise PermissionDenied(
            "scope_undeclared",
            permission,
            f"{method} {template} declares no scope",
            "This is a defect in Noust: every route must be classified in "
            "noust.web.permissions.scopes. Report it; the route is refused until then.",
        )
    await _hold(request, session, scope, rule, permission, by_role=by_role)


async def _hold_rows_of_no_team(request: Request, scope: Scope, rule: Rule) -> None:
    """
    Answer a person behind a central what this server answers them on its own console.

    The central sees every application of this server; the person behind it may be a team's, who holds
    nothing on the server itself (:func:`~noust.web.permissions.principal.scope_of` leaves the server's
    own rows out of their scope, which every list reads through). A database nobody recorded, a job
    that names no application, a site Noust never wrote are the server's: a route addressed to one is
    answered as for one that does not exist.

    Args:
        request: The request.
        scope: The central's scope here, which sees every team and not what is of none.
        rule: The route's rule, addressed to a resource.

    Raises:
        HTTPException: 404 for a resource of no team, with the body of one that does not exist.
    """
    body = await _json_object(request) if any(ref.where == BODY for ref in rule.refs) else None
    scoped = ScopedStore(scope)
    for ref in rule.refs:
        try:
            values = _values(ref, request, body)
        except ValidationError:
            continue  # the handler refuses a call that does not name what it is about
        if not _is_some_team_s(ref, values, scoped):
            raise not_found(ref.kind, "/".join(values))


def _is_some_team_s(ref: Ref, values: list[str], scoped: ScopedStore) -> bool:
    """
    Args:
        ref: What kind of resource.
        values: Its name, from :func:`_values`.
        scoped: A store that sees every team and not what is of none.

    Returns:
        Whether the resource is some team's. A job or a deployment that names an application is, before
        the application is recorded (its first deployment) and after it is gone.
    """
    if ref.kind == JOB:
        return scoped.get_job(values[0]) is not None
    if ref.kind == DEPLOYMENT:
        return not values[0].isdigit() or scoped.get_deployment(int(values[0])) is not None
    return _resolve(ref, values, scoped) is not None


async def _hold(
    request: Request,
    session: dict[str, Any],
    scope: Scope,
    rule: Rule,
    permission: str,
    *,
    by_role: bool,
) -> None:
    """
    Apply one rule to a principal that a team may be what allows the route.

    The payload is left holding what the principal holds where the route's resource lives
    (:func:`~noust.web.permissions.team_roles.settle_at`), so what the handler asks for besides the
    route's permission is answered for that place too.

    Args:
        request: The request.
        session: The authenticated payload.
        scope: The principal's scope.
        rule: The rule that governs the route.
        permission: What the route needs.
        by_role: The principal's role on the server holds all of it, so nothing is refused here.
    """
    if rule.scoping == INSTANCE:
        if not by_role:
            raise _refuse_instance(permission, scope)
        settle_at(session, permissions_at(session, None))
        return
    if rule.scoping in (OPEN, SCOPED):
        # Outside any team the principal holds what its instance role holds: a
        # permission only its team roles add is not valid on a route that is
        # about the server. A SCOPED route is held to the ceiling (the
        # handler narrows to the team it acts in).
        if rule.scoping == OPEN and not by_role:
            ensure_permission(
                request,
                replace_permissions(session, instance_permissions_of(session)),
                permission,
            )
        return
    if rule.scoping != RESOURCE:
        raise ValueError(f"Unknown scoping {rule.scoping!r}")  # a typo in the table
    body = await _json_object(request) if any(ref.where == BODY for ref in rule.refs) else None
    scoped = ScopedStore(scope)
    everywhere: list[frozenset[str]] = []
    for ref in rule.refs:
        try:
            values = _values(ref, request, body)
        except ValidationError:
            if not by_role:
                raise
            # What is missing is the handler's to say to somebody nothing is refused to here.
            everywhere.append(permissions_at(session, None))
            continue
        placed = _resolve(ref, values, scoped)
        if placed is None:
            if scope.restricted:
                raise not_found(ref.kind, "/".join(values))
            # Nothing is hidden from this principal: it is a resource of no team (a site file
            # Noust never recorded, a server nobody took), or none at all, which the handler says.
            placed = _NO_TEAM
        everywhere.append(permissions_at(session, *_place(placed)))
        if not by_role:
            ensure_permission_at(request, session, placed, permission)
        if ref.kind == NODE and route_template(request) == NODE_PROXY_TEMPLATE:
            inner = proxied_path(str(request.scope.get("path", "")))
            if not by_role:
                hold_node_call(request, session, placed, request.method.upper(), inner)
            if _is_the_servers(request.method.upper(), inner):
                # What is the server's is asked of it with what is held over servers, whatever the
                # team it was given to adds: it is what the server is told of the caller.
                everywhere.append(permissions_at(session, None))
    if everywhere:
        settle_at(session, frozenset.intersection(*everywhere))


def _is_the_servers(method: str, inner: str | None) -> bool:
    """
    Args:
        method: The HTTP method.
        inner: A server's own path, from ``/api`` on, or None.

    Returns:
        Whether the route is about that server as a whole.
    """
    matched = match_path(method, inner) if inner is not None else None
    rule = rule_for(method, matched[0]) if matched is not None else None
    return rule is not None and rule.scoping == INSTANCE


def _place(placed: Target) -> tuple[int | None, int | None, int | None]:
    """
    Args:
        placed: Where a resource lives; 0 for what it does not have.

    Returns:
        Its team, project and environment as :func:`permissions_at` takes them.
    """
    return placed.team_id or None, placed.project_id or None, placed.environment_id or None


def hold_node_call(
    request: Request, session: dict[str, Any], placed: Target, method: str, inner: str | None
) -> None:
    """
    Hold a call forwarded to a server of the principal's team to what a team may do.

    A server from before :data:`INSTANCE_PERMISSIONS_SINCE` answers to the
    central's token as it would to the instance, so the table that holds a team
    member on the central is applied here to the server's own path, with the
    resource being the team's whole server: a route that is about the machine is
    refused, one that is about the team's own resources needs the permission *in
    the server's team*, and a path this central does not know (a server newer than
    it) is refused, because nothing says what it reaches.

    Args:
        request: The request, for the audit record of a refusal.
        session: The authenticated payload.
        placed: The server's team.
        method: The HTTP method.
        inner: The server's own path, from ``/api`` on; None when it is not one.

    Raises:
        PermissionDenied: 403 ``instance_scope_required`` for a route that is the
            machine's, ``scope_undeclared`` for a path this central does not
            know, ``permission_denied`` for a permission the principal lacks in
            the server's team.
    """
    matched = match_path(method, inner) if inner else None
    if matched is None:
        raise node_path_unknown(method, inner)
    template, permission = matched
    rule = rule_for(method, template)
    if rule is None:
        raise node_path_unknown(method, inner)
    if rule.scoping == INSTANCE:
        scope = scope_of(session)
        if not scope.holds_on_server(permission):
            raise _refuse_instance(permission, scope)
        return
    if rule.scoping == OPEN:
        # About nobody's resources: what the instance role holds, as on the central.
        ensure_permission(
            request,
            replace_permissions(session, instance_permissions_of(session)),
            permission,
        )
        return
    ensure_permission_at(request, session, placed, permission)


def hold_to_node_version(
    session: dict[str, Any],
    forwarded: Iterable[str] | None,
    node: NodeRecord,
    method: str,
    inner: str,
) -> None:
    """
    Hold back a call whose body may reach the server itself, when that server could not tell.

    A route of a team's whose body can ask for something of the server's refuses that part by what
    the caller may do to the server (:func:`require_instance_scope`), which this central says in a
    header. A server from before :data:`INSTANCE_PERMISSIONS_SINCE` does not read it and would
    take everybody for an administrator of its own, so the whole route waits until it is updated:
    the body is the server's to judge, and this central does not read it twice. The same holds for
    what such a server holds of no team (a database nobody recorded, a job of no application), which
    it shows the central as it shows the instance: a list that may show it, and a route addressed to
    something that may be of no team (:func:`~noust.web.permissions.scopes.reaches_rows_of_no_team`),
    wait for its update when the caller does not hold the route's permission on this central's server.

    Args:
        session: The authenticated payload.
        forwarded: The permissions the server is told the caller holds, or None for a credential
            that is no person (the master token), which is the server's own.
        node: The server.
        method: The HTTP method.
        inner: The server's own path, from ``/api`` on.

    Raises:
        PermissionDenied: 403 ``node_too_old`` when the server's version is older, or not known,
            and the caller does not hold the permission by its role on this central.
    """
    matched = match_path(method, inner)
    if matched is None or forwarded is None:
        return
    template, permission = matched
    needed = SERVER_PARTS.get((method.upper(), template))
    if needed is not None and scope_of(session).holds_on_server(needed):
        needed = None
    if needed is not None and needed not in frozenset(forwarded):
        # The server is told the caller does not hold it, and refuses it in any release.
        needed = None
    if needed is None and reaches_rows_of_no_team(method, template):
        # What is no team's there is answered to the central as to the instance.
        if not scope_of(session).holds_on_server(permission):
            needed = permission
    if needed is None:
        return
    running = parse_version(node.version) if node.version else None
    since = parse_version(INSTANCE_PERMISSIONS_SINCE)
    if running is not None and since is not None and running >= since:
        return
    raise PermissionDenied.from_text("node_too_old", needed, _update_first(node))


def _update_first(node: NodeRecord) -> ServerText:
    """
    Args:
        node: A server older than :data:`INSTANCE_PERMISSIONS_SINCE`, or of a version not known.

    Returns:
        Why a call waits for its update, and how it is lifted.
    """
    if node.version:
        return say(
            "scope.node_too_old",
            node=node.name,
            version=node.version,
            since=INSTANCE_PERMISSIONS_SINCE,
        )
    return say(
        "scope.node_version_unknown",
        node=node.name,
        since=INSTANCE_PERMISSIONS_SINCE,
        command=f"noust node test {node.name}",
    )


def node_path_unknown(method: str, inner: str | None) -> PermissionDenied:
    """
    Args:
        method: The HTTP method.
        inner: The server's own path.

    Returns:
        The refusal of a path this central cannot classify.
    """
    return PermissionDenied(
        "scope_undeclared",
        "unknown",
        f"{method} {inner or '?'} is not a path this central knows",
        "The server is newer than this central, or the path does not exist. A team "
        "uses only what the central can tell is its own; update the central, or an "
        "administrator of the server makes the call.",
    )


def stream_refusal(session: dict[str, Any], placed: Target, inner_stream: str) -> str | None:
    """
    Say why a team member may not open a server's stream through the central.

    The WebSocket twin of :func:`hold_node_call`: the handshake passes the
    middleware, not the router, so the handler asks the same question here, of
    the same kind of table (:data:`~noust.web.permissions.websockets.STREAM_SCOPING`).

    Args:
        session: The authenticated payload.
        placed: The server's team.
        inner_stream: The server's own stream, from ``/ws`` on.

    Returns:
        A sentence when it is refused, None when it may open.
    """
    needed = node_stream_permission(inner_stream)
    if needed is None:
        return "This central does not know that stream of the server"
    held = permissions_at(session, *_place(placed))
    if STREAM_SCOPING.get(stream_template(inner_stream) or "") == INSTANCE:
        if not scope_of(session).holds_on_server(needed):
            return "This stream is about the whole server"
        return None
    if needed not in held:
        return f"This needs the '{needed}' permission in the server's team"
    return None


def settle_stream(session: dict[str, Any], placed: Target, inner_stream: str) -> None:
    """
    Leave a handshake's payload holding what the stream's place says, as :func:`enforce_scope` does.

    Args:
        session: The authenticated payload.
        placed: The server's team.
        inner_stream: The server's own stream, from ``/ws`` on.
    """
    about_the_server = STREAM_SCOPING.get(stream_template(inner_stream) or "") == INSTANCE
    settle_at(
        session,
        permissions_at(session, None)
        if about_the_server
        else permissions_at(session, *_place(placed)),
    )


def resolve_target_for(
    request: Request,
    session: dict[str, Any],
    *,
    permission: str,
    team: str | None = None,
    project: str | None = None,
    environment: str | None = None,
) -> Target:
    """
    Find where something new is created, and check the caller may create it there.

    The one place a creation names its project: an application, a site or a
    database says ``team``, ``project`` and ``environment`` (or leaves them out,
    and is given the caller's active team's defaults), and the caller must hold
    the creation's permission in that team, not merely somewhere.

    Args:
        request: The request, for the audit record of a refusal.
        session: The authenticated payload.
        permission: What creating it needs, such as ``apps.manage``.
        team: A team slug.
        project: A project slug.
        environment: An environment slug.

    Returns:
        The target: team, project and environment ids.

    Raises:
        TeamNotFoundError: 404 when the team, project or environment does not
            exist, or the team is not one the caller sees.
        TeamError: 400 when the request leaves out what cannot be guessed.
        PermissionDenied: 403 when the caller may not do it in that team.
    """
    target = TeamStore().resolve_target(
        scope_of(session), team=team, project=project, environment=environment
    )
    ensure_permission_at(request, session, target, permission)
    return target


def ensure_permission_at(
    request: Request, session: dict[str, Any], placed: Target, permission: str
) -> None:
    """
    Refuse a caller that does not hold a permission where a resource lives.

    Only an account has teams, projects and environments to hold it in; the
    master token, a central and a token nobody owns hold what they hold
    everywhere, which the route's own permission check has already settled.

    Args:
        request: The request, for the audit record of a refusal.
        session: The authenticated payload.
        placed: Where the resource lives; 0 for a project or an environment it
            does not have.
        permission: What is needed, such as ``apps.manage``.

    Raises:
        PermissionDenied: 403 when the caller lacks it there.
    """
    if "team_roles" not in session:
        return
    held = permissions_at(session, *_place(placed))
    ensure_permission(request, replace_permissions(session, held), permission)


def ensure_permission_for(
    request: Request, session: dict[str, Any], domain: str | None, permission: str
) -> None:
    """
    Refuse a caller that does not hold a permission where what a domain names lives.

    For a handler whose route names no application in its path: one read from the body, or kept with
    what the request names.

    Args:
        request: The request, for the audit record of a refusal.
        session: The authenticated payload.
        domain: An application's domain (or a site's), or None for what is the server's and no
            application's.
        permission: What is needed, such as ``apps.deploy``.

    Raises:
        PermissionDenied: 403 when the caller lacks it there.
    """
    scope = scope_of(session)
    if domain is None:
        # A central says what its person holds over the server apart from what a team gives.
        ensure_permission(
            request, replace_permissions(session, scope.instance_permissions), permission
        )
        return
    placed = ScopedStore(scope).placement_of_domain(domain)
    ensure_permission_at(request, session, placed or _NO_TEAM, permission)


def ensure_permission_in_team(
    request: Request, session: dict[str, Any], team_id: int, permission: str
) -> None:
    """
    Refuse a caller that does not hold a permission in one team as a whole.

    Args:
        request: The request, for the audit record of a refusal.
        session: The authenticated payload.
        team_id: The team the permission is needed in.
        permission: What is needed, such as ``apps.manage``.

    Raises:
        PermissionDenied: 403 when the caller lacks it in that team.
    """
    ensure_permission_at(request, session, Target(team_id, 0, 0), permission)


def replace_permissions(session: dict[str, Any], permissions: frozenset[str]) -> dict[str, Any]:
    """
    Args:
        session: An authenticated payload.
        permissions: What it holds for the purpose of one check.

    Returns:
        A copy that holds exactly those, so the standard refusal (message,
        audit record) is the one every other check gives.
    """
    return {**session, "permissions": frozenset(permissions)}


__all__ = [
    "INSTANCE_PERMISSIONS_SINCE",
    "enforce_scope",
    "ensure_permission_at",
    "ensure_permission_for",
    "ensure_permission_in_team",
    "hold_node_call",
    "hold_to_node_version",
    "holds_instance_scope",
    "not_found",
    "replace_permissions",
    "require_instance_scope",
    "resolve_target_for",
    "settle_stream",
    "stream_refusal",
]
