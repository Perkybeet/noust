# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Who is behind a request, read from the payload its credential authenticated.

The payload is the dictionary :func:`noust.web.auth.require_auth` hands to
every endpoint; it has carried ``type``, ``sid`` and ``scope`` since 1.x and
now also carries the account, the role and the permissions. This module is the
one reading of it, so the audit log (:func:`actor_of`), the permission checks
and the fleet headers all name the same principal.
"""

from __future__ import annotations

import importlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from noust.core.teams.scope import Scope
from noust.web.permissions.roles import permissions_for_scope

KIND_ACCOUNT = "account"
KIND_MASTER = "master"
KIND_TOKEN = "token"  # noqa: S105 - a kind of principal, not a credential
KIND_FLEET = "fleet"
KIND_ANONYMOUS = "anonymous"


@dataclass(frozen=True)
class Principal:
    """
    The person or credential a request acts as.

    Attributes:
        kind: ``account``, ``master`` (the master token, in a session or as
            a Bearer), ``token`` (an API token), ``fleet`` (a central acting
            for one of its operators) or ``anonymous``.
        id: The account id, the token's name, or the fleet token's name.
        name: The username, ``master``, ``token:<name>``, or the central's
            operator for a fleet request.
        role: The account's role, or the role a central forwarded.
        via: How the credential arrived: ``session``, ``bearer``, or
            ``fleet:<token name>``.
        source: The client address.
        grant: For the master token, how it holds the console: ``compat``,
            ``break_glass`` or ``recovery``.
        permissions: What it may do.
    """

    kind: str
    id: str | None
    name: str
    role: str | None
    via: str | None
    source: str | None
    grant: str | None
    permissions: frozenset[str]


def permissions_of(payload: Mapping[str, Any]) -> frozenset[str]:
    """
    What a payload may do.

    Args:
        payload: An authenticated payload.

    Returns:
        Its ``permissions``; for a payload built before permissions existed
        (a test double, a WebSocket ticket from 3.0), what its scope allowed.
    """
    granted = payload.get("permissions")
    if granted is not None:
        return frozenset(granted)
    return permissions_for_scope(str(payload.get("scope") or "read"))


def principal_of(payload: Mapping[str, Any] | None) -> Principal:
    """
    Read the principal out of a payload.

    Args:
        payload: An authenticated payload, or None for an anonymous request.

    Returns:
        The principal.
    """
    if not payload:
        return Principal(KIND_ANONYMOUS, None, "anonymous", None, None, None, None, frozenset())
    source = payload.get("ip")
    permissions = permissions_of(payload)
    if payload.get("fleet"):
        token = str(payload.get("token_name") or "fleet")
        return Principal(
            KIND_FLEET,
            token,
            str(payload.get("on_behalf_of") or token),
            payload.get("role"),
            f"fleet:{token}",
            source,
            None,
            permissions,
        )
    if payload.get("account_id") is not None:
        return Principal(
            KIND_ACCOUNT,
            str(payload["account_id"]),
            str(payload.get("username") or payload["account_id"]),
            payload.get("role"),
            str(payload.get("source") or "session"),
            source,
            None,
            permissions,
        )
    kind = payload.get("type")
    if kind == "api_token":
        name = str(payload.get("token_name") or "")
        return Principal(
            KIND_TOKEN,
            name,
            f"token:{name}",
            payload.get("role"),
            # The built-in assistant's token is an actor of its own in the audit trail.
            "assistant" if payload.get("caller") == "assistant" else "bearer",
            source,
            None,
            permissions,
        )
    return Principal(
        KIND_MASTER,
        None,
        "master",
        None,
        "session" if kind == "session" else "bearer",
        source,
        payload.get("grant"),
        permissions,
    )


def actor_of(payload: Mapping[str, Any] | None) -> Any | None:
    """
    The audit log's :class:`noust.core.audit.Actor` for a request.

    Args:
        payload: An authenticated payload, or None.

    Returns:
        The actor, or None while :mod:`noust.core.audit` is not installed:
        callers then record through :class:`noust.web.auth.AuditLogger`.
    """
    try:
        audit = importlib.import_module("noust.core.audit")
    except ImportError:
        return None
    actor_type = getattr(audit, "Actor", None)
    if actor_type is None:
        return None
    principal = principal_of(payload)
    return actor_type(
        kind=principal.kind,
        id=principal.id,
        name=principal.name,
        role=principal.role or principal.grant,
        via=principal.via,
        source=principal.source,
    )


def audit_actor(payload: Mapping[str, Any] | None) -> Any:
    """
    The audit actor of a request, always one.

    :func:`actor_of` answers None while the audit package is not installed; code
    that records an event for an action that must be on record needs an actor
    either way, and an anonymous one is the honest answer when none can be built.

    Args:
        payload: An authenticated payload, or None.

    Returns:
        The :class:`noust.core.audit.Actor`.
    """
    from noust.core.audit import Actor

    found = actor_of(payload)
    return found if found is not None else Actor.anonymous()


def scope_of(payload: Mapping[str, Any] | None) -> Scope:
    """
    Which teams a payload's principal sees, and what it may do to the server itself.

    The master token, a central's fleet token and a token nobody owns act as
    the instance and see every team. An account, and a token an account owns,
    sees what its payload says (``team_roles``, ``sees_all_teams``), written
    where the credential is verified. An account whose payload says nothing
    sees nothing: a principal that cannot be placed in a team is not given the
    whole server.

    What it may do to the server (:meth:`~noust.core.teams.scope.Scope.holds_on_server`) is another
    question. For an account it is what its role on the server holds, never more than the credential
    in hand does (a token may be narrower than its owner), and nothing while a team is hidden from
    it. For the master token, and a token nobody owns, it is what that credential holds. For a central's token it is what the central was admitted with for whoever it speaks for
    (:func:`noust.web.auth.fleet.admit_fleet`): a central sees every application here, and the
    person behind it may be a team's, who is not shown what belongs to no team.

    Args:
        payload: An authenticated payload, or None.

    Returns:
        The scope.
    """
    if not payload:
        return Scope.everything()
    if payload.get("fleet"):
        admitted = payload.get("fleet_instance_permissions")
        on_server = permissions_of(payload) if admitted is None else frozenset(admitted)
        # A person of a team holds nothing on the server: what is no team's here is not theirs. Each
        # route narrows it further to what it reads (noust.web.api.scope.enforce_scope).
        return Scope(sees_all=True, instance_permissions=on_server, server_rows=bool(on_server))
    roles = payload.get("team_roles")
    account = payload.get("account_id")
    if account is None:
        account = payload.get("owner_account_id")
    if roles is None:
        if account is not None:
            return Scope.nothing(int(account))
        # The master token holds everything; a token nobody owns sees every team and still does no
        # more to the server than it was given.
        return Scope(sees_all=True, instance_permissions=permissions_of(payload))
    sees_all = bool(payload.get("sees_all_teams"))
    held = permissions_of(payload)
    declared = payload.get("instance_permissions")
    return Scope(
        team_roles={int(team): str(role) for team, role in roles.items()},
        sees_all=sees_all,
        instance_permissions=(
            (held if declared is None else held & frozenset(declared)) if sees_all else frozenset()
        ),
        account_id=int(account) if account is not None else None,
        project_roles={
            int(p): str(role) for p, role in (payload.get("project_roles") or {}).items()
        },
        environment_roles={
            int(e): str(role) for e, role in (payload.get("environment_roles") or {}).items()
        },
        parent_projects=frozenset(int(p) for p in (payload.get("parent_projects") or ())),
    )
